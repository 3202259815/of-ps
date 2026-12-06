from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    TreasureIllustrationRewardReq,
    TreasureIllustrationRewardRsp,
    StatusCode,
    PackNotice,
)

import utils.db as db
from utils.reward_resolver import resolve_reward
from utils import item_mgr, achieve_track, archaeology

"""
# 考古图鉴领奖 4525 4526
# 各类图鉴条目的登记奖励在对应表的 collection_i_d(-> Reward.json):
#   Book.json book / Treasure.json treasure / Utensil.json utensil /
#   Furniture.json furniture / Shovel.json shovel
领取状态持久化在 claimed_rewards 表(system='treasure_illustration'),
key 格式为 '{archaeology_type}:{entry_id}', db.try_claim 原子去重
"""


def get_collection_reward_id(archaeology_type, entry_id):
    """按图鉴类型与条目 id(兼容表内 i_d 或 item_i_d)查 collection_i_d"""
    row = archaeology.collection_row(archaeology_type, entry_id)
    return row["collection_i_d"] if row is not None else 0


def _claim_key(archaeology_type, entry_id):
    """构建 claimed_rewards 的 key: '{archaeology_type}:{entry_id}'"""
    return f"{archaeology_type}:{entry_id}"


def get_rewarded_ids(player_id, archaeology_type):
    """返回该玩家某图鉴类型下已领取奖励的 entry_id 列表"""
    return archaeology.rewarded_ids(player_id, archaeology_type)


@packet_handler(MsgId.TreasureIllustrationRewardReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        with db.player_scope(session.player_id):
            self._handle(session, data, packet_id)

    def _handle(self, session, data: bytes, packet_id: int):
        req = TreasureIllustrationRewardReq()
        req.ParseFromString(data)

        rsp = TreasureIllustrationRewardRsp()
        rsp.status = StatusCode.StatusCode_OK
        rsp.archaeology_type = req.archaeology_type
        rsp.id = req.id

        row = archaeology.collection_row(req.archaeology_type, req.id)
        if row is None:
            rsp.status = StatusCode.StatusCode_CFG_NOT_FOUND
            session.send(
                MsgId.TreasureIllustrationRewardRsp, rsp, packet_id
            )  # 4525,4526
            return

        pack = PackNotice()
        pack.status = StatusCode.StatusCode_OK
        entry_id = row["i_d"]
        if entry_id in archaeology.rewarded_ids(session.player_id, req.archaeology_type):
            rsp.status = StatusCode.StatusCode_REPEAT_GET_REWARD
            session.send(MsgId.TreasureIllustrationRewardRsp, rsp, packet_id)
            return
        if entry_id not in archaeology.collected_ids(session.player_id).get(req.archaeology_type, ()):
            rsp.status = StatusCode.StatusCode_FAIL
            session.send(
                MsgId.TreasureIllustrationRewardRsp, rsp, packet_id
            )  # 4525,4526
            return
        player_level = db.get_players_info(session.player_id, "level")[0]
        items = resolve_reward(row["collection_i_d"], player_level)
        if not items:
            rsp.status = StatusCode.StatusCode_CFG_NOT_FOUND
            session.send(MsgId.TreasureIllustrationRewardRsp, rsp, packet_id)
            return
        # 资格与奖励校验通过后才占用领取记录，别名归一到配置行 ID。
        if not db.try_claim(
            session.player_id,
            "treasure_illustration",
            _claim_key(req.archaeology_type, entry_id),
        ):
            rsp.status = StatusCode.StatusCode_REPEAT_GET_REWARD
            session.send(
                MsgId.TreasureIllustrationRewardRsp, rsp, packet_id
            )  # 4525,4526
            return
        known_items, _ = archaeology.inventory(session.player_id)
        costs = archaeology.collection_requirements(row)
        if row.get("item_i_d", entry_id) not in known_items and costs:
            if not item_mgr.consume_items(session.player_id, costs, pack_notice=pack, session=session):
                db.rollback_claim(session.player_id, "treasure_illustration", _claim_key(req.archaeology_type, entry_id))
                rsp.status = StatusCode.StatusCode_ITEM_NOT_ENOUGH
                session.send(MsgId.TreasureIllustrationRewardRsp, rsp, packet_id)
                return
        with achieve_track.batch(session):
            item_mgr.grant_items(
                session.player_id,
                items,
                rsp_items=rsp.rewards,
                pack_notice=pack,
                session=session,
            )
            # 每个图鉴条目只允许成功领奖一次，故此事件天然是“收集一种”。
            achieve_track.report(
                session,
                "archaeology_collect",
                archaeology_type=req.archaeology_type,
            )

        session.send(MsgId.TreasureIllustrationRewardRsp, rsp, packet_id)  # 4525,4526
        session.send(MsgId.PackNotice, pack, 0)
