"""家具页面使用独立库存快照和变更通知，数量与背包保持一致。"""

from network.msg_id import MsgId
from proto.net_pb2 import EBagItemTag, FurnitureItemChangeNotice, ItemDetail, StatusCode
from server.scene_data import get_session
from utils import db


def inventory(player_id):
    result = []
    for blob in db.get_item_detail(player_id):
        detail = ItemDetail.FromString(blob)
        if (detail.main_item.item_tag == EBagItemTag.EBagItemTag_Furniture
                and detail.main_item.WhichOneof("item") == "base_item"):
            result.append(detail.main_item.base_item)
    return result


def notify(player_id, details, session=None):
    """把家具总量发给本人；不发给同场景其他玩家。"""
    furniture = [detail for detail in details
                 if detail.main_item.item_tag == EBagItemTag.EBagItemTag_Furniture
                 and detail.main_item.WhichOneof("item") == "base_item"]
    if not furniture:
        return
    target = session if session is not None else next(
        (other for other in get_session() if other.player_id == player_id), None,
    )
    if target is None or getattr(target, "remote", False):
        return
    for detail in furniture:
        notice = FurnitureItemChangeNotice(status=StatusCode.StatusCode_OK)
        notice.furniture_item_info.CopyFrom(detail.main_item.base_item)
        target.send(MsgId.FurnitureItemChangeNotice, notice, 0)
