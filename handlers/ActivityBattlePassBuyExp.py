from config import Config
from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    ActivityBattlePassBuyExpReq,
    ActivityBattlePassBuyExpRsp,
    PackNotice,
    StatusCode,
)

import utils.db as db
from utils import item_mgr


@packet_handler(MsgId.ActivityBattlePassBuyExpReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = ActivityBattlePassBuyExpReq()
        req.ParseFromString(data)

        rsp = ActivityBattlePassBuyExpRsp()
        rsp.status = StatusCode.StatusCode_OK
        rsp.activity_battle_pass_id = req.activity_battle_pass_id

        if not db._bp_level_exps(req.activity_battle_pass_id):
            rsp.status = StatusCode.StatusCode_CFG_NOT_FOUND
            session.send(MsgId.ActivityBattlePassBuyExpRsp, rsp, packet_id)
            return
        currency_id, cost, add_exp = Config.BATTLE_PASS_BUY_EXP

        pack = PackNotice(status=StatusCode.StatusCode_OK)
        if not item_mgr.consume_items(
            session.player_id, [(currency_id, cost)], pack_notice=pack, session=session
        ):
            rsp.status = StatusCode.StatusCode_ITEM_NOT_ENOUGH
            session.send(MsgId.ActivityBattlePassBuyExpRsp, rsp, packet_id)  # 2131,2132
            return

        # 各等级经验取 BattlePass.battle_pass.battle_pass_level_ups。
        lv, total, cur = db.bp_add_exp(
            session.player_id, req.activity_battle_pass_id, add_exp
        )
        rsp.battle_pass_lv = lv
        rsp.total_exp = total
        rsp.current_exp = cur

        session.send(MsgId.ActivityBattlePassBuyExpRsp, rsp, packet_id)  # 2131,2132
        session.send(MsgId.PackNotice, pack, 0)
