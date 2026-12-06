from config import Config
from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    TreasureIllustrationInfoReq,
    TreasureIllustrationInfoRsp,
    EArchaeologyType,
    StatusCode,
)

import utils.db as db
from utils import archaeology
from utils.res_loader import table_rows


"""
# 考古图鉴信息查询 4523 4524
# 返回各类图鉴(书籍/器物/宝藏/铲子)已领奖 id 与考古成就进度
# 已领取状态持久化于 claimed_rewards 表:
#   图鉴登记奖励 system='treasure_illustration', key='{type}:{entry_id}'
#   考古成就奖励 system='treasure_achieve', key=achieve_id
"""


def _rewarded_illustration_ids(player_id, archaeology_type):
    """从 claimed_rewards 表读取该图鉴类型下已领取的 entry_id"""
    return archaeology.rewarded_ids(player_id, archaeology_type)


@packet_handler(MsgId.TreasureIllustrationInfoReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = TreasureIllustrationInfoReq()
        req.ParseFromString(data)

        rsp = TreasureIllustrationInfoRsp()
        rsp.status = StatusCode.StatusCode_OK

        # 各类图鉴已领取的登记奖励 id(持久化于 claimed_rewards)
        rsp.book_reward.extend(
            _rewarded_illustration_ids(
                session.player_id, EArchaeologyType.EArchaeologyType_Book
            )
        )
        rsp.treasure_reward.extend(
            _rewarded_illustration_ids(
                session.player_id, EArchaeologyType.EArchaeologyType_TreasureMap
            )
        )
        rsp.utensil_reward.extend(
            _rewarded_illustration_ids(
                session.player_id, EArchaeologyType.EArchaeologyType_Utensil
            )
        )
        rsp.shovel_reward.extend(
            _rewarded_illustration_ids(
                session.player_id, EArchaeologyType.EArchaeologyType_Shovel
            )
        )

        # 考古成就: ArchaeologyAchieve.json archaeology_achieve 按类型分组
        rewarded_achieves = set(
            int(k) for k in db.get_claimed(session.player_id, "treasure_achieve")
        )
        by_type = {}
        collected = archaeology.collected_ids(session.player_id)
        for e in table_rows("ArchaeologyAchieve", "archaeology_achieve"):
            if not isinstance(e, dict):
                continue
            entries = e.get("items")
            if not isinstance(entries, (list, tuple)):
                continue
            for it in entries:
                if not isinstance(it, dict):
                    continue
                aid = it.get("achieve_i_d")
                if not aid:
                    continue
                a_type = e.get("new_archaeology_type", 0)
                by_type.setdefault(a_type, []).append(aid)
        for a_type in Config.TREASURE_ILLUSTRATION_INFO_ALL_TYPES:
            ta = rsp.achieves.add()
            ta.achieve_type = a_type
            for achieve_id in by_type.get(a_type, ()):
                a = ta.treasure_achieve_.add()
                a.achieve_id = achieve_id
                a.count = len(collected.get(a_type, ()))
                if achieve_id in rewarded_achieves:
                    ta.rewarded_treasure_achieve_id_lst.append(achieve_id)

        session.send(MsgId.TreasureIllustrationInfoRsp, rsp, packet_id)  # 4523,4524
