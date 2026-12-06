from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    GardenFurnitureApplySchemeReq,
    GardenFurnitureApplySchemeRsp,
    GardenFurnitureBatchUpdateNotice,
    FurnitureDetailsInfo,
    PackNotice,
    StatusCode,
)
import utils.db as db
import utils.garden_state as garden_state
from utils import item_mgr
from utils.res_loader import table_rows
from server import furniture_state
from server.scene_data import broadcast_scene

"""
# 应用家具布置方案 2617 2618 -> 2614
"""


@packet_handler(MsgId.GardenFurnitureApplySchemeReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = GardenFurnitureApplySchemeReq()
        req.ParseFromString(data)
        with furniture_state.furniture_lock(session), item_mgr.player_lock(session.player_id):
            self._apply(session, req, packet_id)

    def _apply(self, session, req, packet_id):
        rsp = GardenFurnitureApplySchemeRsp()
        rsp.scheme_id = req.scheme_id

        scheme = garden_state.get_scheme(session.player_id, req.scheme_id)
        if scheme is None:
            # 方案不存在。
            rsp.status = StatusCode.StatusCode_CFG_NOT_FOUND
            session.send(
                MsgId.GardenFurnitureApplySchemeRsp, rsp, packet_id
            )  # 2617,2618
            return

        home_items = {
            row["item_i_d"]: row for row in table_rows("HomeItem", "home_item")
            if isinstance(row, dict) and row.get("item_i_d")
        }
        desired = {}
        needed = {}
        points = 0
        for furniture_id, blob in scheme["furnitures"]:
            detail = FurnitureDetailsInfo.FromString(blob)
            config = home_items.get(detail.furniture_item_id)
            if config is None:
                rsp.status = StatusCode.StatusCode_CFG_NOT_FOUND
                session.send(MsgId.GardenFurnitureApplySchemeRsp, rsp, packet_id)
                return
            if detail.furniture_id != furniture_id or furniture_id in desired:
                rsp.status = StatusCode.StatusCode_BAD_REQ
                session.send(MsgId.GardenFurnitureApplySchemeRsp, rsp, packet_id)
                return
            desired[furniture_id] = detail
            item_id = detail.furniture_item_id
            needed[item_id] = needed.get(item_id, 0) + 1
            points += config.get("home_item_point_num", 0)

        # 已摆放及手持家具都已经扣过库存，可直接用于新方案。
        current = {
            row[3]: FurnitureDetailsInfo.FromString(row[4])
            for row in db.get_furniture(session.scene_id, session.channel_id)
            if row[2] == session.player_id
        }
        for (scene_id, channel_id, furniture_id), item_id in getattr(
            session, "temp_furnitures", {}
        ).items():
            if (scene_id, channel_id) == (session.scene_id, session.channel_id):
                current.setdefault(furniture_id, FurnitureDetailsInfo(
                    furniture_id=furniture_id, furniture_item_id=item_id,
                ))
        placed = {}
        for detail in current.values():
            item_id = detail.furniture_item_id
            placed[item_id] = placed.get(item_id, 0) + 1
        costs = [
            (item_id, count - placed.get(item_id, 0))
            for item_id, count in needed.items() if count > placed.get(item_id, 0)
        ]
        pack = PackNotice(status=StatusCode.StatusCode_OK)
        if not item_mgr.consume_items(session.player_id, costs, pack_notice=pack):
            rsp.status = StatusCode.StatusCode_ITEM_NOT_ENOUGH
            session.send(MsgId.GardenFurnitureApplySchemeRsp, rsp, packet_id)
            return
        for item_id, count in placed.items():
            refund = count - needed.get(item_id, 0)
            if refund > 0:
                item_mgr.grant_single_item(session.player_id, item_id, refund, pack_notice=pack)

        db.replace_furnitures(
            session.scene_id, session.channel_id, session.player_id, scheme["furnitures"]
        )
        furniture_state.untrack_location(session, session.scene_id, session.channel_id)
        if furniture_state.is_temporary_location(session):
            for detail in desired.values():
                furniture_state.track(session, session.scene_id, session.channel_id,
                                      detail.furniture_id, detail.furniture_item_id)
        if session.scene_player.status.id == 7001:
            session.scene_player.ClearField("status")

        rsp.status = StatusCode.StatusCode_OK
        notice = GardenFurnitureBatchUpdateNotice()
        notice.status = StatusCode.StatusCode_OK
        notice.player_id = session.player_id
        notice.new_furniture_list.extend(desired.values())
        notice.furniture_point_num = points

        if pack.items:
            session.send(MsgId.PackNotice, pack, 0)
        session.send(MsgId.GardenFurnitureApplySchemeRsp, rsp, packet_id)  # 2617,2618
        session.send(MsgId.GardenFurnitureBatchUpdateNotice, notice, 0)

        # 通知同场景频道玩家家具批量更新
        broadcast_scene(
            session.scene_id, session.channel_id, MsgId.GardenFurnitureBatchUpdateNotice, notice,
            source=session, exclude=session.player_id,
        )
