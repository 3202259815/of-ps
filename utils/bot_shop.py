# -*- coding: utf-8 -*-
"""签到助手的商店结算：只负责「兑换」与「余额」，商品目录/介绍由后台关键词回复负责。

玩家在关键词回复里看到商品 ID 与价格（比如后台配「商店」→ 网站链接），
然后在私聊里发「兑换 物品ID」即可：扣祈愿石 → 邮件发货（模板 7 商品购买成功）。

命令（只在私聊机器人时生效）
- 兑换 611011 [数量]   扣祈愿石并发邮件（单次上限 50）
- 余额                查祈愿石数量

数据来源
- 商品池：resources/shop/*.json（mkshop3.py 生成，含 id/name/price 依据分类）
- 定价：utils.runtime_settings 的 shop_prices / shop_default_price / shop_currency
- 上架条件：分类可上架（非 _不可发放_*）且该物品有导出图标（shop_image）
"""

import logging
import os
import threading
import time

from network.msg_id import MsgId
from proto.net_pb2 import (
    Character,
    ItemDetail,
    MailBriefData,
    MailContentType,
    PackNotice,
    ReceiveMailNotice,
    StatusCode,
)

import utils.db as db
from utils import item_mgr, mail_rewards, pb_create

logger = logging.getLogger(__name__)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MAX_BUY = 50           # 单次兑换最大数量
MAIL_MODEL = 7         # Mail.json: 7 = 商品购买成功
PURCHASE_LOG = os.path.join(ROOT, "logs", "shop_bot.log")

_lock = threading.Lock()
_by_id = None          # {item_id: (cat_name, item_dict)}
_cur_name = None       # 货币名

_BUY = ("兑换", "购买", "buy")


# ---------------------------------------------------------------- 数据加载

def _res_dir():
    try:
        from config import Config
        base = str(getattr(Config, "RESOURCES_PATH", "resources") or "resources")
    except Exception:
        base = "resources"
    if not os.path.isabs(base):
        base = os.path.join(ROOT, base)
    return base


def _has_icon(cat, item_id):
    d = os.path.join(_res_dir(), "shop_image", cat)
    for ext in (".webp", ".png"):
        if os.path.exists(os.path.join(d, "%d%s" % (item_id, ext))):
            return True
    return False


def _load():
    """建 item_id → (分类, 商品) 的索引（进程内缓存）。只收可上架且有图标的。"""
    global _by_id, _cur_name
    if _by_id is not None:
        return _by_id
    with _lock:
        if _by_id is not None:
            return _by_id
        import io
        import json

        from utils import runtime_settings

        root = os.path.join(_res_dir(), "shop")
        cats_off = runtime_settings.shop_cats_off()
        items_off = runtime_settings.shop_items_off()
        by_id = {}
        n_cat = 0
        try:
            with io.open(os.path.join(root, "index.json"), encoding="utf-8") as f:
                index = json.load(f)
        except Exception:
            logger.exception("bot_shop: 读 index.json 失败")
            index = {"categories": []}
        for c in index.get("categories") or []:
            name = (c.get("name") or "").strip()
            if not name or name.startswith("_不可发放_") or c.get("shop") is False:
                continue
            if name in cats_off:
                logger.info("bot_shop: 分类已下架，跳过 %s", name)
                continue
            try:
                with io.open(os.path.join(root, c.get("file") or ""), encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                logger.exception("bot_shop: 读分类失败 %s", name)
                continue
            got = 0
            for it in data.get("items") or []:
                try:
                    iid = int(it.get("id") or 0)
                except Exception:
                    continue
                if not iid or iid in by_id or iid in items_off or not _has_icon(name, iid):
                    continue
                by_id[iid] = (name, it)
                got += 1
            if got:
                n_cat += 1
        _cur_name = _currency_name(int(runtime_settings.shop_currency()))
        logger.info("bot_shop: 上架 %d 类 / %d 件，货币 %s", n_cat, len(by_id), _cur_name)
        _by_id = by_id
        return _by_id


def _currency_name(item_id):
    try:
        from utils.res_loader import res
        for r in res["Item"]["item"]["datas"]:
            if int(r["i_d"]) == int(item_id):
                for t in res["String_Simplified"]["string_item_text"]["datas"]:
                    if int(t["i_d"]) == int(item_id):
                        seq = t.get("text") or []
                        if seq and seq[0]:
                            return seq[0]
                break
    except Exception:
        pass
    return {125: "祈愿石", 101: "金币", 102: "星石", 108: "钻石"}.get(int(item_id), "祈愿石")


def _price(cat):
    from utils import runtime_settings
    try:
        return int(runtime_settings.shop_price_of(cat))
    except Exception:
        return 100


def reload():
    """后台改了价格/商品后调用，丢弃缓存。"""
    global _by_id
    with _lock:
        _by_id = None


def _plog(msg):
    try:
        os.makedirs(os.path.dirname(PURCHASE_LOG), exist_ok=True)
        line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
        with open(PURCHASE_LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def _cur():
    _load()
    return _cur_name or "祈愿石"


def _currency_id():
    from utils import runtime_settings
    try:
        return int(runtime_settings.shop_currency())
    except Exception:
        return 125


def _balance(player_id):
    try:
        return int(item_mgr.get_num(int(player_id), _currency_id()))
    except Exception:
        logger.exception("bot_shop: 查余额失败 player=%s", player_id)
        return 0


# ---------------------------------------------------------------- 兑换

def _parse_int(s):
    try:
        return int(str(s).strip().lstrip("#"))
    except Exception:
        return None


def _count_arg(s):
    """解析数量：返回 (数值, 单位)。单位 pack=份，item=个/件。"""
    t = str(s or "").strip()
    unit = "pack"
    for suf in ("个", "件"):
        if t.endswith(suf):
            t, unit = t[:-1], "item"
            break
    if t.endswith("份"):
        t, unit = t[:-1], "pack"
    t = t.strip().lstrip("#").strip()
    if t[:1] in ("x", "X", "×", "*"):
        t = t[1:].strip()
    try:
        return int(t), unit
    except Exception:
        return None, unit


def _notify_mail(session, title, content):
    """直接发放的商品不走附件，但照旧发一封「已到账」通知邮件（无附件）。"""
    def _write(player_id):
        row = db.db.execute(
            "SELECT MAX(mail_id) FROM mail WHERE player_id=?", (player_id,)
        ).fetchone()
        mid = (row[0] or 0) + 1
        mail = MailBriefData(
            mail_id=mid,
            model_id=MAIL_MODEL,
            send_time=int(time.time()),
            overdue_day=0,
            content_type=MailContentType.MailContentType_TEXT,
            sender="签到助手",
            title=title,
            content=content,
        )
        db.set_mail(player_id, mid, mail.SerializeToString())
        return mail

    mail = db.db.run(_write, session.player_id)
    notice = ReceiveMailNotice(status=StatusCode.StatusCode_OK)
    notice.mail.CopyFrom(mail)
    session.send(MsgId.ReceiveMailNotice, notice, 0)


def _owns_character(player_id, char_id):
    """玩家角色列表里是否已有该角色（角色唯一，不能重复拥有）。"""
    try:
        for blob in db.get_characters(player_id):
            c = Character()
            c.ParseFromString(blob)
            if c.character_id == char_id:
                return True
    except Exception:
        logger.exception("bot_shop: 检查角色拥有失败 player=%s char=%s", player_id, char_id)
    return False


def _buy_character(session, cat, item_id, name):
    """角色类商品：唯一、不可叠加、不能用邮件发放（邮件领取会丢 character 块），
    直接走 item_mgr.grant_items 发到角色列表。"""
    from utils import runtime_settings

    price = int(runtime_settings.shop_price_for(cat, item_id))
    if _owns_character(session.player_id, item_id):
        return "你已经拥有角色「%s」了，同一角色只能兑换一次。" % name
    cur_id = _currency_id()
    bal = _balance(session.player_id)
    if bal < price:
        return "「%s」需要 %d %s，你只有 %d，还差 %d。" % (
            name, price, _cur(), bal, price - bal,
        )
    pack = PackNotice(status=StatusCode.StatusCode_OK)
    try:
        ok = item_mgr.consume_items(
            session.player_id, [(cur_id, price)], pack_notice=pack, session=session
        )
    except Exception:
        logger.exception("bot_shop: 角色扣费异常 player=%s item=%s", session.player_id, item_id)
        return "兑换失败：扣费出错了，请稍后再试。"
    if not ok:
        return "兑换失败：%s不足（需要 %d，你只有 %d）。" % (
            _cur(), price, _balance(session.player_id),
        )
    try:
        session.send(MsgId.PackNotice, pack, 0)
    except Exception:
        logger.exception("bot_shop: 发扣费包失败 player=%s", session.player_id)
    grant_pack = PackNotice(status=StatusCode.StatusCode_OK)
    try:
        item_mgr.grant_items(
            session.player_id, [(item_id, 1)], pack_notice=grant_pack, session=session
        )
        session.send(MsgId.PackNotice, grant_pack, 0)
    except Exception:
        logger.exception("bot_shop: 角色发放失败 player=%s item=%s", session.player_id, item_id)
        try:
            back = PackNotice(status=StatusCode.StatusCode_OK)
            item_mgr.grant_items(
                session.player_id, [(cur_id, price)], pack_notice=back, session=session
            )
            session.send(MsgId.PackNotice, back, 0)
        except Exception:
            logger.exception("bot_shop: 角色退款失败 player=%s item=%s", session.player_id, item_id)
        return "兑换失败：发放角色出错了，%s 已退回。" % _cur()
    left = _balance(session.player_id)
    try:
        _notify_mail(
            session,
            "商店兑换成功",
            "你在商店兑换了角色「%s」，花费 %d %s。\n"
            "角色已直接发放到你的角色列表，不需要在本邮件里领取。"
            % (name, price, _cur()),
        )
    except Exception:
        logger.exception(
            "bot_shop: 角色兑换通知邮件失败 player=%s item=%s", session.player_id, item_id
        )
    _plog("player=%s CHAR item=%s cat=%s cost=%s left=%s" % (
        session.player_id, item_id, cat, price, left))
    logger.info(
        "bot_shop: player=%s 兑换角色 %s(%s) 花费 %s %s，余额 %s，已直接发放",
        session.player_id, item_id, name, price, _cur(), left,
    )
    return "兑换成功！\n角色「%s」已直接发放到角色列表（不用去邮箱领取）。\n花费 %d %s，余额 %d %s。" % (
        name, price, _cur(), left, _cur(),
    )


def _deliver_direct(session, cat, item_id, name, num, per, price, total_items, cost):
    """后台给这个商品开了「直发」：扣费后用 give 直接进背包，另发一封邮件通知。"""
    cur_id = _currency_id()
    bal = _balance(session.player_id)
    if bal < cost:
        return "「%s」单价 %d %s（每份 %d 个），%d 份需要 %d，你只有 %d，还差 %d。" % (
            name, price, _cur(), per, num, cost, bal, cost - bal,
        )
    pack = PackNotice(status=StatusCode.StatusCode_OK)
    try:
        ok = item_mgr.consume_items(
            session.player_id, [(cur_id, cost)], pack_notice=pack, session=session
        )
    except Exception:
        logger.exception("bot_shop: 直发扣费异常 player=%s item=%s", session.player_id, item_id)
        return "兑换失败：扣费出错了，请稍后再试。"
    if not ok:
        return "兑换失败：%s不足（需要 %d，你只有 %d）。" % (
            _cur(), cost, _balance(session.player_id),
        )
    try:
        session.send(MsgId.PackNotice, pack, 0)
    except Exception:
        logger.exception("bot_shop: 直发扣费包发送失败 player=%s", session.player_id)

    grant_pack = PackNotice(status=StatusCode.StatusCode_OK)
    try:
        item_mgr.grant_items(
            session.player_id, [(item_id, total_items)],
            pack_notice=grant_pack, session=session,
        )
        session.send(MsgId.PackNotice, grant_pack, 0)
    except Exception:
        logger.exception("bot_shop: 直发失败 player=%s item=%s", session.player_id, item_id)
        try:
            back = PackNotice(status=StatusCode.StatusCode_OK)
            item_mgr.grant_items(
                session.player_id, [(cur_id, cost)], pack_notice=back, session=session
            )
            session.send(MsgId.PackNotice, back, 0)
        except Exception:
            logger.exception("bot_shop: 直发退款失败 player=%s item=%s", session.player_id, item_id)
        return "兑换失败：发放出错了，%s 已退回。" % _cur()

    left = _balance(session.player_id)
    try:
        _notify_mail(
            session,
            "商店兑换成功",
            "你在商店兑换了「%s」×%d（%d 份，每份 %d 个），花费 %d %s。\n"
            "商品已直接发放到你的背包，不需要在本邮件里领取。"
            % (name, total_items, num, per, cost, _cur()),
        )
    except Exception:
        logger.exception("bot_shop: 直发通知邮件失败 player=%s item=%s", session.player_id, item_id)

    _plog("player=%s GIVE item=%s packs=%s per=%s total=%s cat=%s cost=%s left=%s" % (
        session.player_id, item_id, num, per, total_items, cat, cost, left))
    logger.info(
        "bot_shop: player=%s 直发 %s x%s（%s 份 x%s）花费 %s %s，余额 %s",
        session.player_id, item_id, total_items, name, num, per, cost, _cur(), left,
    )
    return "兑换成功！\n%s ×%d（%d 份，每份 %d 个）\n花费 %d %s，余额 %d %s。\n商品已直接发放到背包，并已发邮件通知。" % (
        name, total_items, num, per, cost, _cur(), left, _cur(),
    )


def _buy(session, arg, num_arg):
    item_id = _parse_int(arg)
    if not item_id:
        return "兑换格式：发送「兑换 物品ID」，例如「兑换 611011」；商品 ID 见商店页面。"
    raw, unit = _count_arg(num_arg) if num_arg else (1, "pack")
    if not raw or raw <= 0:
        raw, unit = 1, "pack"
    hit = _load().get(item_id)
    if not hit:
        return "没有找到物品 %d。请确认 ID 是否写对，或该商品不在售卖范围内。" % item_id
    cat, it = hit
    from utils import runtime_settings as _rs
    if not _rs.cat_on(cat) or not _rs.item_on(cat, item_id):
        return "「%s」已下架，暂时无法兑换。" % ((it.get("name") or "").strip() or item_id)
    name = (it.get("name") or "").strip() or str(item_id)
    # 角色类商品：默认直发（唯一、不可叠加）；后台把「直发」关掉时改走邮件，
    # 领取时 handlers/OperateMails.py 会识别角色并调用 grant_character。
    try:
        is_char = bool(item_mgr._is_character_item(item_id))
    except Exception:                # noqa: BLE001
        logger.exception("bot_shop: 角色判定失败 item=%s", item_id)
        is_char = False
    if is_char and _owns_character(session.player_id, item_id):
        return "你已经拥有角色「%s」了，同一角色只能兑换一次。" % name
    if is_char:
        from utils import runtime_settings as _rs_char
        flag = _rs_char.give_flag(item_id)
        if flag is None or flag:
            return _buy_character(session, cat, item_id, name)
    from utils import runtime_settings
    price = int(runtime_settings.shop_price_for(cat, item_id))
    per = max(1, int(runtime_settings.shop_qty_for(cat, item_id)))
    if is_char:
        per = 1                     # 角色唯一，一份就是 1 个
    # 传「个/件」时按件数折算份数（向上取整），保证至少拿到要求数量
    num = raw if unit == "pack" else max(1, (int(raw) + per - 1) // per)
    if is_char:
        num = 1                     # 角色只能换一个
    if num > MAX_BUY:
        return "一次最多兑换 %d 件" % MAX_BUY
    total_items = per * num
    cost = price * num
    if runtime_settings.give_flag(item_id) == 1:
        return _deliver_direct(
            session, cat, item_id, name, num, per, price, total_items, cost
        )
    cur_id = _currency_id()
    bal = _balance(session.player_id)
    if bal < cost:
        return "「%s」单价 %d %s（每份 %d 个），%d 份需要 %d，你只有 %d，还差 %d。" % (
            name, price, _cur(), per, num, cost, bal, cost - bal,
        )
    # 1) 扣费
    pack = PackNotice(status=StatusCode.StatusCode_OK)
    try:
        ok = item_mgr.consume_items(
            session.player_id, [(cur_id, cost)], pack_notice=pack, session=session
        )
    except Exception:
        logger.exception("bot_shop: 扣费异常 player=%s item=%s", session.player_id, item_id)
        return "兑换失败：扣费出错了，请稍后再试。"
    if not ok:
        return "兑换失败：%s不足（需要 %d，你只有 %d）。" % (_cur(), cost, _balance(session.player_id))
    try:
        session.send(MsgId.PackNotice, pack, 0)
    except Exception:
        logger.exception("bot_shop: 发扣费包失败 player=%s", session.player_id)
    # 2) 邮件发货
    try:
        reward = pb_create.make_item(item_id, total_items, session.player_id)
        if not reward.main_item.item_id:  # 配置表里没有这个物品
            raise ValueError("make_item 返回空物品 item_id=%s" % item_id)
        reward.pack_type = ItemDetail.PackType.PackType_TempStorageArea
        mail = mail_rewards._create_mail(session.player_id, [reward], MAIL_MODEL, 0)
        notice = ReceiveMailNotice(status=StatusCode.StatusCode_OK)
        notice.mail.CopyFrom(mail)
        session.send(MsgId.ReceiveMailNotice, notice, 0)
    except Exception:
        logger.exception("bot_shop: 发货失败 player=%s item=%s", session.player_id, item_id)
        # 发货失败则退款，避免白扣
        try:
            back = PackNotice(status=StatusCode.StatusCode_OK)
            item_mgr.grant_items(
                session.player_id, [(cur_id, cost)], pack_notice=back, session=session
            )
            session.send(MsgId.PackNotice, back, 0)
        except Exception:
            logger.exception("bot_shop: 退款失败 player=%s item=%s", session.player_id, item_id)
        return "兑换失败：发货出错了，%s 已退回。" % _cur()
    left = _balance(session.player_id)
    _plog("player=%s item=%s packs=%s per=%s total=%s cat=%s cost=%s left=%s" % (
        session.player_id, item_id, num, per, total_items, cat, cost, left))
    logger.info(
        "bot_shop: player=%s 兑换 %s x%s（%s 份 x%s）花费 %s %s，余额 %s，已发邮件",
        session.player_id, item_id, total_items, name, num, per, cost, _cur(), left,
    )
    return "兑换成功！\n%s ×%d（%d 份，每份 %d 个）\n花费 %d %s，余额 %d %s。\n商品已通过邮件发送，去邮箱查收～" % (
        name, total_items, num, per, cost, _cur(), left, _cur(),
    )


# ---------------------------------------------------------------- 入口

def handle(session, text):
    """只处理「兑换 / 余额」；其它（含「商店」）返回 False，交给后台关键词表。"""
    t = (text or "").strip()
    if not t:
        return False
    low = t.lower()
    if t.startswith("余额") or low in ("bal", "balance", "balance?"):
        _say(session, "你的%s：%d" % (_cur(), _balance(session.player_id)))
        return True
    for kw in _BUY:
        if t.startswith(kw) or low.startswith(kw):
            rest = t[len(kw):].strip().replace("　", " ").split()
            if not rest:
                _say(session, "兑换格式：发送「兑换 物品ID」，例如「兑换 611011」")
                return True
            _say(session, _buy(session, rest[0], rest[1] if len(rest) > 1 else None))
            return True
    return False


def _say(session, text):
    from utils import bot_checkin
    try:
        bot_checkin.ensure_bot()
        bot_checkin.ensure_friend(session.player_id)
        bot_checkin.reply(session, text)
    except Exception:
        logger.exception("bot_shop: 回复失败 player=%s", getattr(session, "player_id", None))
