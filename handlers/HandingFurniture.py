from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import HandingFurnitureReq, HandingFurnitureRsp, ItemDetail, StatusCode, EBagItemTag
import utils.db as db
from server import furniture_state
from utils.res_loader import table_rows


@packet_handler(MsgId.HandingFurnitureReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = HandingFurnitureReq()
        req.ParseFromString(data)
        with furniture_state.furniture_lock(session):
            self._hold(session, req, packet_id)

    def _hold(self, session, req, packet_id):
        rsp = HandingFurnitureRsp()
        pending = getattr(session, "pending_furniture", None)
        location = (session.scene_id, session.channel_id)
        item_id = req.item_id
        if not item_id and pending and pending[:2] == location:
            item_id = pending[2]
        config = next((row for row in table_rows("HomeItem", "home_item")
                       if isinstance(row, dict) and row.get("item_i_d") == item_id), None)
        item = db.get_item_detail(session.player_id, item_id) if config else None
        detail = ItemDetail.FromString(item) if item else None
        if (detail is None or detail.main_item.item_tag != EBagItemTag.EBagItemTag_Furniture
                or detail.main_item.WhichOneof("item") != "base_item"
                or detail.main_item.base_item.num < 1):
            rsp.status = StatusCode.StatusCode_FURNITURE_NOT_EXIST
            session.send(MsgId.HandingFurnitureRsp, rsp, packet_id)
            return
        rsp.status = StatusCode.StatusCode_OK
        # 用玩家实例 id 分配器分配家具实例 id, 与背包/家具持久化同一 id 体系
        rsp.furniture_id = db.get_instance_id(session.player_id)
        session.pending_furniture = (*location, item_id, rsp.furniture_id)

        # HandingFurniture* -> SendAction -> SceneInterActionPlayStatus 从背包取出
        # PlaceFurniture 放置
        session.send(MsgId.HandingFurnitureRsp, rsp, packet_id)
