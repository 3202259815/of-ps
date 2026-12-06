from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    PlayerEnergyInfoRsp,
    StatusCode,
    EBagItemTag,
)

import utils.db as db
from utils import refresh, stamina


@packet_handler(MsgId.PlayerEnergyInfoReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        rsp = PlayerEnergyInfoRsp()
        rsp.status = StatusCode.StatusCode_OK
        stamina.sync_session(session)
        rsp.energy_buy_num = db.get_purchase_count(session.player_id, "energy", refresh.day_index())

        energy_blob = db.get_item_detail(session.player_id, 11)
        if energy_blob:
            rsp.energy_item.ParseFromString(energy_blob)
        rsp.energy_item.main_item.item_tag = EBagItemTag.EBagItemTag_Energy

        session.send(MsgId.PlayerEnergyInfoRsp, rsp, packet_id)
