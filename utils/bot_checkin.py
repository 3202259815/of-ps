"""签到助手机器人：给每个玩家默认加一个好友，私聊它即可每日签到。

设计要点：
- 机器人在 players 表里有一条真实记录（player_id 固定），好友列表能正常渲染昵称/头像。
- 头像用新玩家默认头像（41101）。
- 好友关系双向写入 friend 表，状态直接是 FRIEND；登录、注册、打开好友列表时都会补一次，保证新号也有。
- 签到用 db.try_claim(player_id, "bot_checkin", 日期键) 去重，日期键按「凌晨 6 点换日」计算。
- 奖励走 item_mgr.grant_items，带 PackNotice。
- 玩家消息与机器人回复都写入 chat_messages（pair_key = 小id:大id），重新打开私聊能看到历史。
"""

import logging
import time

from network.msg_id import MsgId
from proto.net_pb2 import (
    ChatChannelType,
    ChatMsgNotice,
    FriendStatus,
    PackNotice,
    StatusCode,
)

import utils.db as db
from utils import item_mgr

logger = logging.getLogger(__name__)

BOT_ID = 9000001
BOT_NAME = "签到助手"
BOT_HEAD = 41101  # 新玩家默认头像
ITEM_ID = 125
ITEM_NUM = 100
RESET_HOUR = 6
CLAIM_SYSTEM = "bot_checkin"

_ALREADY = "今天已经签到过啦，明天早上 6 点之后再发「签到」吧～"
_OK_T = "签到成功！获得祈愿石 ×%d，明天早上 6 点后可再次签到。"


def _reward_num():
    """每次发奖前现读配置，后台改完立刻生效（不用重启）。"""
    try:
        from utils import runtime_settings

        return max(1, int(runtime_settings.bot_checkin_num()))
    except Exception:            # noqa: BLE001
        return ITEM_NUM


def _ok_text(n):
    return _OK_T % int(n)
_FAIL = "签到服务暂时不可用，请稍后再试。"


def day_key(now=None):
    """按凌晨 6 点换日：6 点之前算前一天。"""
    ts = time.time() if now is None else float(now)
    shifted = ts - RESET_HOUR * 3600
    return time.strftime("%Y-%m-%d", time.localtime(shifted))


def _player_exists(player_id):
    try:
        row = db.get_players_info(player_id, "player_id")
    except Exception:
        return False
    return bool(row)


def ensure_bot():
    """确保机器人自己在 players 表里存在，昵称/头像正确。"""
    try:
        if not _player_exists(BOT_ID):
            db.init_player(BOT_ID)
        db.set_players_info(BOT_ID, "player_name", BOT_NAME)
        db.set_players_info(BOT_ID, "head", BOT_HEAD)
        db.set_players_info(BOT_ID, "level", 99)
    except Exception:
        logger.exception("bot_checkin: ensure bot failed")
        return False
    return True


def ensure_friend(player_id):
    """确保玩家与机器人是好友（幂等）。"""
    try:
        pid = int(player_id)
    except Exception:
        return False
    if pid == BOT_ID:
        return False
    try:
        db.init_friend(pid, BOT_ID)
        db.set_friend_info(pid, BOT_ID, "friend_status", FriendStatus.FriendStatus_FRIEND)
        db.set_friend_info(BOT_ID, pid, "friend_status", FriendStatus.FriendStatus_FRIEND)
    except Exception:
        logger.exception("bot_checkin: ensure friend failed player=%s", pid)
        return False
    return True


def _profile_of(player_id):
    try:
        head, badge, name, frame = db.get_players_info(
            int(player_id), "head,team_leader_badge,player_name,avatar_frame"
        )
    except Exception:
        return 0, 0, "", 0
    return (head or 0), (badge or 0), (name or ""), (frame or 0)


def _append_history(session, message):
    """把一条聊天写入私聊历史（pair_key 用 小id:大id）。"""
    try:
        a, b = sorted((int(session.player_id), BOT_ID))
        db.append_chat_history(
            ChatChannelType.ChatChannel_Private,
            message,
            "%d:%d" % (a, b),
            scene_id=int(getattr(session, "scene_id", 0) or 0),
            channel_id=int(getattr(session, "channel_id", 0) or 0),
        )
    except Exception:
        logger.exception("bot_checkin: append history failed player=%s", session.player_id)


def reply(session, text):
    """以机器人身份给玩家发一条私聊消息（同时记录到历史）。"""
    notice = ChatMsgNotice()
    notice.status = StatusCode.StatusCode_OK
    notice.type = ChatChannelType.ChatChannel_Private
    notice.msg.player_id = BOT_ID
    notice.msg.head = BOT_HEAD
    notice.msg.name = BOT_NAME
    notice.msg.text = text
    notice.msg.send_time = int(time.time() * 1000)
    session.send(MsgId.ChatMsgNotice, notice, 0)
    _append_history(
        session,
        {
            "player_id": BOT_ID,
            "head": BOT_HEAD,
            "badge": 0,
            "name": BOT_NAME,
            "text": text,
            "expression": 0,
            "send_time": notice.msg.send_time,
            "avatar_frame": 0,
        },
    )
    return notice


def _grant(session):
    pack = PackNotice()
    pack.status = StatusCode.StatusCode_OK
    item_mgr.grant_items(
        session.player_id,
        [(ITEM_ID, _reward_num())],
        pack_notice=pack,
        session=session,
    )
    session.send(MsgId.PackNotice, pack, 0)


def _append_player_msg(session, text):
    """把玩家发给机器人的那句话写入私聊历史（无论后面走关键词还是签到）。"""
    head, badge, name, frame = _profile_of(session.player_id)
    _append_history(
        session,
        {
            "player_id": int(session.player_id),
            "head": head,
            "badge": badge,
            "name": name,
            "text": text or "",
            "expression": 0,
            "send_time": int(time.time() * 1000),
            "avatar_frame": frame,
        },
    )


def handle_checkin(session, text=""):
    """处理玩家发给机器人的私聊：记录玩家消息 → 判定 → 发奖 → 回话（也记录）。"""
    _append_player_msg(session, text)
    # 商店指令优先（商店/兑换/余额），其余再走关键词表与签到
    try:
        from utils import bot_shop
        if bot_shop.handle(session, text):
            return None
    except Exception:
        logger.exception("bot_checkin: shop handle failed player=%s", session.player_id)
    if keyword_reply(session, text):
        return None

    key = day_key()
    try:
        first = db.try_claim(session.player_id, CLAIM_SYSTEM, key)
    except Exception:
        logger.exception("bot_checkin: try_claim failed player=%s", session.player_id)
        reply(session, _FAIL)
        return _FAIL
    if not first:
        reply(session, _ALREADY)
        return _ALREADY
    try:
        _grant(session)
    except Exception:
        logger.exception("bot_checkin: grant failed player=%s", session.player_id)
        db.rollback_claim(session.player_id, CLAIM_SYSTEM, key)
        reply(session, _FAIL)
        return _FAIL
    num = _reward_num()
    logger.info(
        "bot_checkin: player=%s day=%s granted %sx%s",
        session.player_id,
        key,
        num,
        ITEM_ID,
    )
    msg = _ok_text(num)
    reply(session, msg)
    return msg


def init_all():
    """启动时调用：建机器人 + 给所有已有玩家补好友关系。"""
    if not ensure_bot():
        return 0
    ids = []
    try:
        ids = [int(x) for x in (db.get_player_ids() or [])]
    except Exception:
        logger.exception("bot_checkin: list players failed")
    for pid in ids:
        ensure_friend(pid)
    logger.info("bot_checkin: ready, seeded %d players", len(ids))
    return len(ids)


def send_greeting(session):
    """玩家上线时，机器人主动发一条私聊（内容由后台配置）。"""
    try:
        from utils import runtime_settings
        g = runtime_settings.bot_greeting()
    except Exception:
        g = {"enabled": True, "text": ""}
    text = (g.get("text") or "").strip()
    if not g.get("enabled") or not text:
        return False
    try:
        ensure_bot()
        ensure_friend(session.player_id)
        reply(session, text)
        return True
    except Exception:
        logger.exception("send_greeting failed player=%s", getattr(session, "player_id", None))
        return False


def keyword_reply(session, text):
    """命中后台配置的关键词就回复，返回 True 表示已处理。"""
    try:
        from utils import runtime_settings
        table = runtime_settings.bot_replies()
    except Exception:
        return False
    t = (text or "").strip()
    if not t:
        return False
    for it in table:
        if it["keyword"] in t:
            try:
                ensure_bot(); ensure_friend(session.player_id); reply(session, it["reply"])
            except Exception:
                logger.exception("keyword_reply failed")
            return True
    return False
