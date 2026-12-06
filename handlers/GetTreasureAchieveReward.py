from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    GetTreasureAchieveRewardReq,
    GetTreasureAchieveRewardRsp,
    StatusCode,
    PackNotice,
)

import utils.db as db
from utils.reward_resolver import resolve_reward
from utils import item_mgr, archaeology

"""
# 领取考古成就奖励 4527 4528
# 配置: ArchaeologyAchieve.json archaeology_achieve
#   items: [{achieve_i_d, reward_i_d}], reward_i_d -> Reward.json
#   new_archaeology_type 对应 EArchaeologyType(缺省 0=Book)
领取状态持久化在 claimed_rewards 表(system='treasure_achieve'), db.try_claim 原子去重
"""


def get_achieve_reward_id(achieve_id):
    """按 achieve_i_d 查 ArchaeologyAchieve.json 的 reward_i_d"""
    config = archaeology.achieve_config(achieve_id)
    return config[1] if config is not None else 0


@packet_handler(MsgId.GetTreasureAchieveRewardReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = GetTreasureAchieveRewardReq()
        req.ParseFromString(data)

        rsp = GetTreasureAchieveRewardRsp()

        config = archaeology.achieve_config(req.achieve_id)
        if config is None:
            rsp.status = StatusCode.StatusCode_CFG_NOT_FOUND
            session.send(MsgId.GetTreasureAchieveRewardRsp, rsp, packet_id)  # 4527,4528
            return

        kind, reward_id, required = config
        if str(req.achieve_id) in db.get_claimed(session.player_id, "treasure_achieve"):
            rsp.status = StatusCode.StatusCode_REPEAT_GET_REWARD
        elif req.archaeology_type != kind:
            rsp.status = StatusCode.StatusCode_BAD_REQ
        elif len(archaeology.collected_ids(session.player_id).get(kind, ())) < required:
            rsp.status = StatusCode.StatusCode_FAIL
        else:
            rsp.status = StatusCode.StatusCode_OK

        # 返回全部已领取的成就 id
        rsp.rewarded_achieve_ids.extend(
            sorted(
                int(k) for k in db.get_claimed(session.player_id, "treasure_achieve")
            )
        )

        if rsp.status != StatusCode.StatusCode_OK:
            session.send(MsgId.GetTreasureAchieveRewardRsp, rsp, packet_id)  # 4527,4528
            return

        player_level = db.get_players_info(session.player_id, "level")[0]
        items = resolve_reward(reward_id, player_level)
        if not items:
            rsp.status = StatusCode.StatusCode_CFG_NOT_FOUND
            session.send(MsgId.GetTreasureAchieveRewardRsp, rsp, packet_id)
            return
        if not db.try_claim(session.player_id, "treasure_achieve", req.achieve_id):
            rsp.status = StatusCode.StatusCode_REPEAT_GET_REWARD
            session.send(MsgId.GetTreasureAchieveRewardRsp, rsp, packet_id)
            return
        rsp.rewarded_achieve_ids.append(req.achieve_id)
        pack = PackNotice(status=StatusCode.StatusCode_OK)
        item_mgr.grant_items(
            session.player_id,
            items,
            rsp_items=rsp.items,
            pack_notice=pack,
            session=session,
        )

        session.send(MsgId.GetTreasureAchieveRewardRsp, rsp, packet_id)  # 4527,4528
        session.send(MsgId.PackNotice, pack, 0)
