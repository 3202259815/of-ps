from config import Config
import time

from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    PlayerEnergyBuyReq,
    PlayerEnergyBuyRsp,
    ItemDetail,
    PackNotice,
    StatusCode,
)

import utils.db as db
from utils import item_mgr
from utils.res_loader import res
from utils.pb_create import make_item
from utils import refresh
from utils import achieve_track


@packet_handler(MsgId.PlayerEnergyBuyReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = PlayerEnergyBuyReq()
        req.ParseFromString(data)

        rsp = PlayerEnergyBuyRsp()
        rsp.status = StatusCode.StatusCode_OK

        # 当日购买次数持久化(purchase_counts 按游戏日区分)
        day = str(refresh.day_index())
        times = int(db.get_purchase_count(session.player_id, 'energy', int(day)) or 0)

        # 精力上限按玩家等级查 Level.player_level.player_energy(50级=800)
        energy_max = Config.BASE_ENERGY_MAX
        row = db.get_players_info(session.player_id, "level")
        if row:
            level = row[0]
            for e in res.get("Level", {}).get("player_level", {}).get("datas") or ():
                if e.get("i_d") == level:
                    energy_max = e.get("player_energy", Config.BASE_ENERGY_MAX)
                    break

        # 先读精力, 已满时不扣星石直接失败(无精力已满专用错误码, 用 FAIL)
        if item_mgr.get_num(session.player_id, Config.ENERGY_ITEM_ID) >= energy_max:
            rsp.status = StatusCode.StatusCode_FAIL
            rsp.energy_buy_num = times
            session.send(MsgId.PlayerEnergyBuyRsp, rsp, packet_id)  # 1053,1054
            return

        tiers = Config.PLAYER_ENERGY_BUY_TIERS
        currency_id, cost, add = tiers[min(times, len(tiers) - 1)]

        rsp1 = PackNotice()
        rsp1.status = StatusCode.StatusCode_OK

        if not item_mgr.consume_items(
            session.player_id,
            [(currency_id, cost)],
            pack_notice=rsp1,
            session=session,
        ):
            rsp.status = StatusCode.StatusCode_ITEM_NOT_ENOUGH
            rsp.energy_buy_num = times
            session.send(MsgId.PlayerEnergyBuyRsp, rsp, packet_id)  # 1053,1054
            return

        # 增加精力(按等级上限封顶, 封顶发放走 player_lock 后直读 db)
        with item_mgr.player_lock(session.player_id):
            item = ItemDetail()
            item_b = db.get_item_detail(session.player_id, Config.ENERGY_ITEM_ID)
            if item_b:
                item.ParseFromString(item_b)
            else:
                make_item(Config.ENERGY_ITEM_ID, 0, session.player_id, item)
            item.main_item.base_item.num = min(
                item.main_item.base_item.num + add, energy_max
            )
            db.set_item_detail(
                session.player_id, item.SerializeToString(), Config.ENERGY_ITEM_ID, None
            )
        rsp.items.add().CopyFrom(item)
        rsp1.items.add().CopyFrom(item)

        rsp.energy_buy_num = db.add_purchase_count(session.player_id, 'energy', int(day), 1)

        achieve_track.report(session, "energy_restore")

        session.send(MsgId.PlayerEnergyBuyRsp, rsp, packet_id)  # 购买精力 1053 1054
        session.send(MsgId.PackNotice, rsp1, 0)
