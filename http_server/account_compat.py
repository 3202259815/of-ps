"""登录器兼容接口：给 D:\\OpenSpace_Extract\\launcher 用的 /account/* 一组路由。

主库自己那套是 /api/login + /open/oauth 网页流；这里只是把同一批账号
（users 表 + players 表）包成登录器能直接调用的 JSON 接口，不引入新的账号体系。
"""

from __future__ import annotations

import logging
import secrets

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import utils.db as db
from utils import bot_checkin, runtime_settings

logger = logging.getLogger(__name__)

router = APIRouter(tags=["account-compat"])


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
        if isinstance(body, dict):
            return body
    except Exception:
        pass
    try:
        form = await request.form()
        return {k: v for k, v in form.items()}
    except Exception:
        return {}


def _err(msg: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg})


def _user_by_token(uid: int, token: str):
    if not uid or not token:
        return None
    row = db.db.execute(
        "SELECT id, username, user_token FROM users WHERE id=?", (int(uid),)
    ).fetchone()
    if not row:
        return None
    if str(row[2]) != str(token):
        return None
    return row


def _profile_of(user_id: int) -> dict:
    player_id = db.get_player_id(user_id)
    name = ""
    birthday = ""
    try:
        name = db.get_players_info(player_id, "player_name")[0] or ""
    except Exception:
        pass
    try:
        birthday = db.get_players_info(player_id, "birthday")[0] or ""
    except Exception:
        pass
    return {"uid": user_id, "player_id": player_id, "nickname": name, "birthday": birthday}


@router.post("/account/login")
async def account_login(request: Request):
    """账号密码登录；不存在时主库底层会自动建号（等价于登录器里的自动注册）。"""
    body = await _json_body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username or not password:
        return _err("账号和密码不能为空")

    user = db.get_sdk_user_info(username, password)
    if not user:
        return _err("密码错误")

    uid = int(user["id"])
    token = user.get("user_token") or ""
    prof = _profile_of(uid)
    logger.info("[account] login uid=%s username=%s", uid, user.get("username"))
    return JSONResponse(
        {
            "ok": True,
            "uid": uid,
            "username": user.get("username") or username,
            "token": token,
            "nickname": prof["nickname"],
            "birthday": prof["birthday"],
        }
    )


@router.post("/account/register")
async def account_register(request: Request):
    """登录器的"自动注册"分支会先调这里；主库登录本身已能建号，这里做显式落库。"""
    if not runtime_settings.allow_register():
        return _err("新玩家注册已关闭（可在后台管理页开启）")
    body = await _json_body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    nickname = str(body.get("nickname") or "").strip()
    birthday = str(body.get("birthday") or "").strip()
    if not username or not password:
        return _err("账号和密码不能为空")
    if len(password) < 6:
        return _err("密码至少 6 位")

    exists = db.db.execute(
        "SELECT id FROM users WHERE username=?", (username,)
    ).fetchone()
    if exists:
        return _err("账号已存在，请直接登录（无需注册）")

    user = db.get_sdk_user_info(username, password)
    if not user:
        return _err("注册失败，请重试")
    uid = int(user["id"])
    prof = _profile_of(uid)
    if nickname:
        try:
            db.set_players_info(prof["player_id"], "player_name", nickname)
        except Exception as exc:
            logger.warning("set nickname failed: %s", exc)
    if birthday:
        try:
            db.set_players_info(prof["player_id"], "birthday", birthday)
        except Exception as exc:
            logger.warning("set birthday failed: %s", exc)
    try:
        bot_checkin.ensure_bot()
        bot_checkin.ensure_friend(prof["player_id"])
    except Exception:
        logger.warning("bot_checkin seed failed", exc_info=True)
    logger.info("[account] register uid=%s username=%s", uid, username)
    return JSONResponse({"ok": True, "uid": uid, "username": username, "token": user.get("user_token")})


@router.post("/account/check")
async def account_check(request: Request):
    body = await _json_body(request)
    username = str(body.get("username") or "").strip()
    if not username:
        return _err("账号不能为空")
    row = db.db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    return JSONResponse({"ok": True, "exists": bool(row)})


@router.post("/account/update")
async def account_update(request: Request):
    body = await _json_body(request)
    uid = int(body.get("uid") or 0)
    token = str(body.get("token") or "")
    nickname = str(body.get("nickname") or "").strip()
    birthday = str(body.get("birthday") or "").strip()

    if not _user_by_token(uid, token):
        return _err("登录状态无效")

    player_id = db.get_player_id(uid)
    if nickname:
        if len(nickname.encode("utf-8")) > 48:
            return _err("昵称太长（最多 16 个汉字 / 48 字节）")
        try:
            if db.get_player_name_exists(nickname):
                cur = db.get_players_info(player_id, "player_name")[0] or ""
                if cur != nickname:
                    return _err("昵称已被占用")
        except Exception:
            pass
        db.set_players_info(player_id, "player_name", nickname)
    if birthday:
        db.set_players_info(player_id, "birthday", birthday)

    prof = _profile_of(uid)
    logger.info("[account] update uid=%s nickname=%s", uid, nickname)
    return JSONResponse({"ok": True, **prof})


@router.get("/account/profile")
async def account_profile(uid: int = 0, request: Request = None):
    if not uid:
        return _err("缺少 uid")
    return JSONResponse({"ok": True, **_profile_of(int(uid))})


@router.post("/account/touch_token")
async def account_touch_token(request: Request):
    """换发 token（登录器未使用，留给以后多端登录）。"""
    body = await _json_body(request)
    uid = int(body.get("uid") or 0)
    token = str(body.get("token") or "")
    if not _user_by_token(uid, token):
        return _err("登录状态无效")
    new_token = secrets.token_hex(16)
    db.db.execute("UPDATE users SET user_token=? WHERE id=?", (new_token, uid))
    return JSONResponse({"ok": True, "uid": uid, "token": new_token})
