"""后台管理网页：玩家列表 / 发放物品 / 发放全部物品。

复用 utils.cmd_exec.give 的实现（与游戏内 GM 指令同一套逻辑），
额外提供资源表的物品搜索，方便在网页上挑物品。
"""
import json
import logging
import hashlib
import hmac
import html
import mimetypes
import os
import threading

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from urllib.parse import parse_qs, quote
from fastapi.staticfiles import StaticFiles

import utils.cmd_exec as ce
from config import Config

logger = logging.getLogger("admin")

app = FastAPI(title="of-ps admin", docs_url=None, redoc_url=None)

# 商品图标（从 bundle 导出，按商店分类分目录）：/shop_image/<分类>/<物品ID>.webp
_SHOP_IMG_DIR = os.path.join(str(getattr(Config, "RESOURCES_PATH", "resources")), "shop_image")
mimetypes.add_type("image/webp", ".webp")
try:
    os.makedirs(_SHOP_IMG_DIR, exist_ok=True)
    app.mount("/shop_image", StaticFiles(directory=_SHOP_IMG_DIR), name="shop_image")
except Exception:      # noqa: BLE001
    logger.exception("admin: /shop_image 挂载失败（%s）", _SHOP_IMG_DIR)

_ITEMS = None          # [{id, tag, quality, name, desc}]
_ITEMS_LOCK = threading.Lock()

_ICON_MAP = None       # {物品ID: 分类目录名}
_ICON_LOCK = threading.Lock()


def _icon_map():
    """扫描 shop_image 目录，建立 物品ID -> 分类目录 的索引（进程内缓存）。"""
    global _ICON_MAP
    with _ICON_LOCK:
        if _ICON_MAP is not None:
            return _ICON_MAP
        mapping = {}
        try:
            for cat in os.listdir(_SHOP_IMG_DIR):
                folder = os.path.join(_SHOP_IMG_DIR, cat)
                if not os.path.isdir(folder):
                    continue
                for name in os.listdir(folder):
                    stem, ext = os.path.splitext(name)
                    if ext.lower() in (".webp", ".png") and stem.isdigit():
                        mapping.setdefault(int(stem), cat)
        except FileNotFoundError:
            mapping = {}
        except OSError:
            logger.exception("admin: 扫描商品图标目录失败（%s）", _SHOP_IMG_DIR)
        _ICON_MAP = mapping
        logger.info("admin: 图标索引 %d 项", len(mapping))
        return _ICON_MAP


def _icon_url(item_id):
    """返回物品图标的 HTTP 地址；没有图标时返回 None。"""
    try:
        iid = int(item_id)
    except (TypeError, ValueError):
        return None
    cat = _icon_map().get(iid)
    if not cat:
        return None
    for ext in (".webp", ".png"):
        if os.path.isfile(os.path.join(_SHOP_IMG_DIR, cat, "%d%s" % (iid, ext))):
            return "/shop_image/%s/%d%s" % (quote(cat), iid, ext)
    return None


def _token_ok(request: Request) -> bool:
    need = (getattr(Config, "ADMIN_TOKEN", "") or "").strip()
    if not need:
        return True
    got = request.headers.get("x-admin-token") or request.query_params.get("token") or ""
    return got == need


def _res_path(*parts) -> str:
    return os.path.join(str(getattr(Config, "RESOURCES_PATH", "resources")), *parts)


def _load_items():
    global _ITEMS
    with _ITEMS_LOCK:
        if _ITEMS is not None:
            return _ITEMS
        rows, names = [], {}
        try:
            with open(_res_path("data", "Item.json"), encoding="utf-8") as fp:
                data = json.load(fp)
            rows = (data.get("item") or {}).get("datas") or []
        except Exception as exc:            # noqa: BLE001
            logger.warning("load Item.json failed: %s", exc)
        try:
            with open(_res_path("data", "String_Simplified.json"), encoding="utf-8") as fp:
                names = (json.load(fp).get("string_item_text") or {}).get("datas") or {}
            if isinstance(names, list):
                names = {str(n.get("i_d")): n for n in names}
        except Exception as exc:            # noqa: BLE001
            logger.warning("load String failed: %s", exc)
        out = []
        for row in rows:
            iid = row.get("i_d")
            nrow = names.get(str(iid)) or {}
            texts = nrow.get("text") or nrow.get("texts") or []
            name = texts[0] if texts else ""
            desc = texts[1] if len(texts) > 1 else ""
            out.append({
                "id": iid,
                "tag": row.get("new_bag_item_tag"),
                "quality": row.get("quality"),
                "name": name,
                "desc": desc,
            })
        _ITEMS = out
        return _ITEMS


def _sessions():
    fn = getattr(ce, "get_session", None)
    if fn is None:
        return []
    try:
        return list(fn())
    except Exception:                       # noqa: BLE001
        return []


def _players():
    online = {}
    for s in _sessions():
        try:
            online[int(s.player_id)] = True
        except Exception:                   # noqa: BLE001
            pass
    try:
        import utils.db as udb
        conn = getattr(udb, "db", None)
        if conn is not None and hasattr(conn, "execute"):
            cur = conn.execute(
                "SELECT player_id, player_name FROM players ORDER BY player_id ASC"
            )
        else:
            cur = udb.execute(
                "SELECT player_id, player_name FROM players ORDER BY player_id ASC"
            )
        rows = cur.fetchall()
    except Exception as exc:                # noqa: BLE001
        logger.warning("query players failed: %s", exc)
        rows = []
    out = []
    for row in rows:
        try:
            pid = int(row[0])
        except Exception:                   # noqa: BLE001
            continue
        name = row[1] if len(row) > 1 and row[1] is not None else ""
        out.append({"uid": pid, "name": name, "online": bool(online.get(pid))})
    return out


def _run_give(uid: int, item, num: int):
    args = ["give", str(int(uid)), str(item)]
    if num and num > 0:
        args.append(str(int(num)))
    ce.give(args)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    if not _token_ok(request):
        return HTMLResponse("<h3>需要 token</h3>", status_code=403)
    return HTMLResponse(PAGE, status_code=200)


@app.get("/api/players")
async def api_players(request: Request):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    players = _players()
    return {"ok": True, "players": players, "online": sum(1 for p in players if p["online"])}


@app.get("/api/items")
async def api_items(request: Request, q: str = "", page: int = 1, page_size: int = 60,
                    ids: str = ""):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    items = _load_items()
    q = (q or "").strip()
    want = None
    if (ids or "").strip():
        want = set()
        for part in ids.split(","):
            part = part.strip()
            if part.isdigit():
                want.add(int(part))
        if not want:
            want = None
    if want is not None:
        hits = [it for it in items if it["id"] in want]
    elif q:
        low = q.lower()
        hits = [
            it for it in items
            if str(it["id"]) == q
            or str(it["id"]).startswith(q)
            or (it["name"] and low in str(it["name"]).lower())
        ]
    else:
        hits = items[:]
    total = len(hits)
    size = max(1, min(int(page_size or 60), 200))
    pages = max(1, (total + size - 1) // size)
    page = max(1, min(int(page or 1), pages))
    start = (page - 1) * size
    rows = []
    for it in hits[start:start + size]:
        row = dict(it)
        row["icon_url"] = _icon_url(it.get("id"))
        rows.append(row)
    return {
        "ok": True, "total": total, "page": page, "pages": pages, "page_size": size,
        "items": rows,
    }


@app.get("/api/items/cats")
async def api_item_cats(request: Request):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    cats = _load_shop_all()
    out = [{"category": n, "count": c["count"], "blocked": bool(c["blocked"])}
           for n, c in cats.items() if c["count"]]
    out.sort(key=lambda r: (r["blocked"], -r["count"], r["category"]))
    return {"ok": True, "total_items": sum(c["count"] for c in cats.values()), "categories": out}


@app.get("/api/items/browse")
async def api_items_browse(request: Request, category: str = "", q: str = "",
                           page: int = 1, page_size: int = 60):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    rows = _shop_flat_all()
    cat = (category or "").strip()
    q = (q or "").strip()
    if cat:
        rows = [r for r in rows if r["category"] == cat]
    if q:
        low = q.lower()
        rows = [r for r in rows
                if str(r["id"]) == q
                or str(r["id"]).startswith(q)
                or low in (r["name"] or "").lower()]
    total = len(rows)
    size = max(1, min(int(page_size or 60), 200))
    pages = max(1, (total + size - 1) // size)
    page = max(1, min(int(page or 1), pages))
    start = (page - 1) * size
    return {
        "ok": True, "total": total, "page": page, "pages": pages, "page_size": size,
        "category": cat or "全部分类",
        "items": rows[start:start + size],
    }


@app.post("/api/give")
async def api_give(request: Request):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    body = await request.json()
    try:
        uid = int(body.get("uid"))
        num = int(body.get("num") or 1)
    except Exception:                       # noqa: BLE001
        return JSONResponse({"ok": False, "error": "uid / num 必须是数字"}, status_code=400)
    item = body.get("item")
    if item in (None, ""):
        return JSONResponse({"ok": False, "error": "缺少 item"}, status_code=400)
    try:
        _run_give(uid, item, num)
    except Exception as exc:                # noqa: BLE001
        logger.exception("give failed")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    return {"ok": True, "uid": uid, "item": item, "num": num,
            "note": "玩家不在线时指令不会生效"}


@app.post("/api/give_all")
async def api_give_all(request: Request):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    body = await request.json()
    try:
        uid = int(body.get("uid"))
    except Exception:                       # noqa: BLE001
        return JSONResponse({"ok": False, "error": "uid 必须是数字"}, status_code=400)
    try:
        _run_give(uid, "all", 1)
    except Exception as exc:                # noqa: BLE001
        logger.exception("give all failed")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    return {"ok": True, "uid": uid, "item": "all", "note": "玩家不在线时指令不会生效"}



# ---------------- 注册开关 / 邮件 ----------------
import time as _time

from proto.net_pb2 import MailBriefData, MailContentType
from utils import runtime_settings as rsettings
from utils import item_mgr as _item_mgr


def _parse_items(text):
    """把 "108 1488891" 这种多行文本解析成 [[id, num], ...]。"""
    out = []
    for line in str(text or "").replace(",", "\n").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.replace("x", " ").replace("*", " ").split()
        try:
            item_id = int(parts[0])
            num = int(parts[1]) if len(parts) > 1 else 1
        except Exception:
            continue
        if item_id > 0 and num > 0:
            out.append([item_id, num])
    return out


def _items_text(items):
    return "\n".join("%s %s" % (i, n) for i, n in (items or []))


def _existing_mail_ids(player_id):
    """返回该玩家已存在的 mail_id 集合（通过 db.get_mail 解析，避免依赖 db.execute）。"""
    ids = set()
    try:
        blobs = ce.db.get_mail(int(player_id)) or []
    except Exception:
        return ids
    for blob in blobs:
        try:
            m = MailBriefData()
            m.ParseFromString(blob)
            ids.add(int(m.mail_id))
        except Exception:
            continue
    return ids


def _next_mail_id(player_id):
    """单调递增且不复用：取已有最大 id + 1，且不低于 100。"""
    ids = _existing_mail_ids(player_id)
    cur_max = max(ids) if ids else 0
    nid = max(cur_max + 1, 100)
    while nid in ids:
        nid += 1
    return nid


_VALID_ITEM_IDS = None


def _valid_item_ids():
    """配置表里存在的物品 ID 集合（进程内只构建一次，约 6ms）。"""
    global _VALID_ITEM_IDS
    if _VALID_ITEM_IDS is None:
        ids = set()
        try:
            for r in ce.res["Item"]["item"]["datas"]:
                ids.add(int(r["i_d"]))
        except Exception:
            logger.exception("load item ids failed")
        _VALID_ITEM_IDS = ids
    return _VALID_ITEM_IDS


def _bad_item_ids(items):
    """返回 items 里不存在于配置表的物品 ID 列表（空列表=全部合法）。"""
    ids = _valid_item_ids()
    bad = []
    for item_id, _num in items or []:
        try:
            iid = int(item_id)
        except Exception:
            bad.append(item_id)
            continue
        if iid not in ids:
            bad.append(iid)
    return bad


def _build_mail(mail_id, sender, title, content, items, overdue_day=3650):
    mail = MailBriefData()
    mail.mail_id = int(mail_id)
    mail.sender = sender or "aac"
    mail.content_type = MailContentType.MailContentType_TEXT
    mail.send_time = int(_time.time())
    mail.title = title or "of-ps"
    mail.content = content or ""
    mail.overdue_day = int(overdue_day or 3650)
    for item_id, num in items or []:
        tmp = mail.items.add()
        tmp.item_id = int(item_id)
        tmp.num = int(num)
    return mail


@app.get("/api/settings")
async def api_settings_get(request: Request):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    s = rsettings.load()
    wm = rsettings.welcome_mail()
    return {
        "ok": True,
        "allow_register": bool(s.get("allow_register", True)),
        "welcome_mail": {
            "sender": wm.get("sender", "aac"),
            "title": wm.get("title", ""),
            "content": wm.get("content", ""),
            "overdue_day": wm.get("overdue_day", 3650),
            "items_text": _items_text(wm.get("items")),
        },
    }


@app.post("/api/settings")
async def api_settings_post(request: Request):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    body = await request.json()
    payload = {}
    if "allow_register" in body:
        payload["allow_register"] = bool(body.get("allow_register"))
    wm = body.get("welcome_mail")
    if isinstance(wm, dict):
        _bad = _bad_item_ids(_parse_items(wm.get("items_text")))
        if _bad:
            return JSONResponse(
                {"ok": False, "error": "欢迎邮件附件里有不存在的物品 ID：%s" % ", ".join(str(x) for x in _bad[:10])},
                status_code=400,
            )
        payload["welcome_mail"] = {
            "sender": str(wm.get("sender") or "aac"),
            "title": str(wm.get("title") or "of-ps"),
            "content": str(wm.get("content") or ""),
            "overdue_day": int(wm.get("overdue_day") or 3650),
            "items": _parse_items(wm.get("items_text")),
        }
    s = rsettings.save(**payload)
    logger.info("settings updated: %s", list(payload))
    return {"ok": True, "allow_register": bool(s.get("allow_register", True))}



def _push_mail(uid, mail):
    """在线玩家实时收件：先推 ReceiveMailNotice(1128)，再推一次 GetMailsRsp(1122) 全量兜底。"""
    import os, time
    try:
        from proto.net_pb2 import ReceiveMailNotice, GetMailsRsp, StatusCode
    except Exception as exc:
        _plog("import failed: %s" % exc)
        return 0
    try:
        from network.msg_id import MsgId
    except Exception:
        MsgId = getattr(ce, "MsgId", None)
    if MsgId is None:
        _plog("MsgId missing")
        return 0
    try:
        sessions = _sessions() or []
    except Exception as exc:
        _plog("sessions failed: %s" % exc)
        return 0
    hit = 0
    for session in sessions:
        try:
            pid = int(getattr(session, "player_id", 0) or 0)
            if pid != int(uid):
                continue
            addr = "%s" % (getattr(session, "addr", "?"),)
            notice = ReceiveMailNotice()
            notice.status = StatusCode.StatusCode_OK
            notice.mail.CopyFrom(mail)
            session.send(MsgId.ReceiveMailNotice, notice, 0)
            try:
                rsp = GetMailsRsp()
                rsp.status = StatusCode.StatusCode_OK
                for blob in (ce.db.get_mail(int(uid)) or []):
                    rsp.mails.add().ParseFromString(blob)
                session.send(MsgId.GetMailsRsp, rsp, 0)
            except Exception as exc:
                _plog("GetMailsRsp build failed: %s" % exc)
            hit += 1
            _plog("uid=%s mail_id=%s -> %s OK(1128+1122)" % (uid, getattr(mail, "mail_id", "?"), addr))
        except Exception as exc:
            _plog("send failed: %s" % exc)
            continue
    if not hit:
        _plog("uid=%s online_sessions=%d HIT=0 (player offline?)" % (uid, len(sessions)))
    return hit


def _plog(msg):
    import os, time
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs", "mail_push.log")
        path = os.path.normpath(path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


@app.post("/api/mail/send")
async def api_mail_send(request: Request):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    body = await request.json()
    try:
        uid = int(body.get("uid"))
    except Exception:
        return JSONResponse({"ok": False, "error": "uid 必须是数字"}, status_code=400)
    wm = rsettings.welcome_mail()
    title = str(body.get("title") or wm.get("title") or "of-ps")
    content = str(body.get("content") if body.get("content") is not None else wm.get("content") or "")
    sender = str(body.get("sender") or wm.get("sender") or "aac")
    items = _parse_items(body.get("items_text")) or list(wm.get("items") or [])
    if not body.get("skip_check"):
        bad = _bad_item_ids(items)
        if bad:
            return JSONResponse(
                {"ok": False, "error": "物品 ID 在配置表里不存在：%s" % ", ".join(str(x) for x in bad[:10])},
                status_code=400,
            )
    try:
        mail_id = _next_mail_id(uid)
        mail = _build_mail(mail_id, sender, title, content, items, wm.get("overdue_day", 3650))
        ce.db.set_mail(uid, mail_id, mail.SerializeToString())
        pushed = _push_mail(uid, mail)
    except Exception as exc:
        logger.exception("send mail failed")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    return {"ok": True, "uid": uid, "mail_id": mail_id, "title": title, "pushed": pushed,
            "items": items, "note": "邮件已入库，玩家打开邮箱即可看到"}


@app.post("/api/mail/blast")
async def api_mail_blast(request: Request):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    body = await request.json()
    wm = rsettings.welcome_mail()
    title = str(body.get("title") or wm.get("title") or "of-ps")
    content = str(body.get("content") if body.get("content") is not None else wm.get("content") or "")
    sender = str(body.get("sender") or wm.get("sender") or "aac")
    items = _parse_items(body.get("items_text")) or list(wm.get("items") or [])
    if not body.get("skip_check"):
        bad = _bad_item_ids(items)
        if bad:
            return JSONResponse(
                {"ok": False, "error": "物品 ID 在配置表里不存在：%s" % ", ".join(str(x) for x in bad[:10])},
                status_code=400,
            )
    sent, failed = [], []
    for p in _players():
        try:
            mail_id = _next_mail_id(p["uid"])
            mail = _build_mail(mail_id, sender, title, content, items, wm.get("overdue_day", 3650))
            ce.db.set_mail(p["uid"], mail_id, mail.SerializeToString())
            _push_mail(p["uid"], mail)
            sent.append(p["uid"])
        except Exception as exc:
            failed.append([p["uid"], str(exc)])
    return {"ok": True, "sent": len(sent), "failed": failed[:5], "title": title}



@app.get("/api/mail/list")
async def api_mail_list(request: Request, uid: int = 0):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    if not uid:
        return JSONResponse({"ok": False, "error": "缺少 uid"}, status_code=400)
    out = []
    try:
        blobs = ce.db.get_mail(int(uid)) or []
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    for blob in blobs:
        try:
            m = MailBriefData()
            m.ParseFromString(blob)
            out.append({
                "mail_id": int(m.mail_id),
                "sender": m.sender,
                "title": m.title,
                "items": [[int(i.item_id), int(i.num)] for i in m.items],
                "send_time": int(m.send_time),
            })
        except Exception:
            continue
    out.sort(key=lambda x: x["mail_id"], reverse=True)
    return {"ok": True, "uid": int(uid), "count": len(out), "mails": out[:20]}


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>开放空间 · 后台管理</title>
<style>
* { box-sizing: border-box; }
body { margin:0; font:14px/1.6 "Microsoft YaHei",system-ui,sans-serif; background:#0f1218; color:#e6e8ee; }
header { padding:0 20px; background:#161b24; border-bottom:1px solid #232a36; display:flex; gap:18px; align-items:center; height:54px; }
header h1 { font-size:16px; margin:0; font-weight:600; white-space:nowrap; }
.badge { font-size:12px; padding:2px 8px; border-radius:10px; background:#1f2733; color:#8fb8ff; white-space:nowrap; }
nav { display:flex; gap:4px; margin-left:8px; }
nav button { background:transparent; border:none; border-bottom:2px solid transparent; border-radius:0; padding:8px 16px; color:#8a93a6; }
nav button.on { color:#e6e8ee; border-bottom-color:#2f6fed; }
main { display:grid; grid-template-columns: 300px 1fr; height:calc(100vh - 54px); }
aside { border-right:1px solid #232a36; overflow:auto; padding:10px; }
section { padding:16px 20px; overflow:auto; }
input,button,select,textarea { font:inherit; background:#1b2130; color:#e6e8ee; border:1px solid #2b3444; border-radius:6px; padding:6px 9px; }
textarea { resize:vertical; }
button { cursor:pointer; }
button.primary { background:#2f6fed; border-color:#2f6fed; }
button.warn { background:#8b3a3a; border-color:#8b3a3a; }
button:hover { filter:brightness(1.1); }
button:disabled { opacity:.45; cursor:not-allowed; filter:none; }
.p { padding:7px 9px; border-radius:6px; cursor:pointer; display:flex; justify-content:space-between; gap:8px; }
.p:hover { background:#1b2130; }
.p.active { background:#233150; }
.p .u { color:#8a93a6; font-size:12px; }
.dot { width:7px; height:7px; border-radius:50%; display:inline-block; margin-right:6px; background:#4a5262; }
.dot.on { background:#38c172; box-shadow:0 0 6px #38c172; }
.row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-bottom:10px; }
.card { background:#161b24; border:1px solid #232a36; border-radius:8px; padding:14px; margin-bottom:14px; }
.card h3 { margin:0 0 10px; font-size:14px; font-weight:600; display:flex; align-items:center; gap:8px; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th,td { text-align:left; padding:5px 6px; border-bottom:1px solid #202734; }
th { color:#8a93a6; font-weight:500; }
.tip { color:#8a93a6; font-size:12px; }
#msg { min-height:22px; color:#8fb8ff; }
#items tbody tr { cursor:pointer; }
#items tbody tr:hover { background:#1b2130; }
.page { display:none; }
.page.on { display:block; }
.narrow { width:150px; }
.catbox { max-height:50vh; overflow:auto; border:1px solid #232a36; border-radius:8px; padding:6px; background:#12171f; }
.cat { display:flex; justify-content:space-between; gap:8px; padding:5px 8px; border-radius:6px; cursor:pointer; font-size:13px; }
.cat:hover { background:#1b2130; }
.cat.on { background:#233150; }
.cat .n { color:#8a93a6; font-size:12px; }
.cat.bad { color:#c9a1a1; }
.pick { border:1px solid #232a36; border-radius:8px; background:#12171f; padding:10px; }
.chips { display:flex; flex-wrap:wrap; gap:6px; min-height:30px; margin-bottom:8px; }
.chip { display:flex; align-items:center; gap:6px; background:#1b2130; border:1px solid #2b3444; border-radius:6px; padding:3px 6px; font-size:12px; }
.chip img { width:22px; height:22px; object-fit:contain; border-radius:4px; background:#0f1218; }
.chip b { color:#8fb8ff; font-weight:600; }
.chip button { padding:0 4px; background:transparent; border:none; color:#ff8d96; font-size:13px; line-height:1; }
.plist { display:grid; grid-template-columns:repeat(auto-fill,minmax(190px,1fr)); gap:6px; max-height:200px; overflow:auto; margin-top:8px; }
.pitem { display:flex; align-items:center; gap:8px; background:#1b2130; border:1px solid #2b3444; border-radius:6px; padding:5px 6px; cursor:pointer; }
.pitem:hover { border-color:#2f6fed; }
.pitem img { width:30px; height:30px; object-fit:contain; border-radius:5px; background:#0f1218; flex:0 0 auto; }
.pitem .n { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.pitem .i { color:#8a93a6; font-size:11px; }
</style></head><body>
<header>
  <h1>开放空间 · 后台管理</h1>
  <nav>
    <button id="tab-items" class="on" onclick="showPage('items')">发放物品</button>
    <button id="tab-mail" onclick="showPage('mail')">邮箱系统</button><a href="/bot" style="margin-left:18px;color:#9aa4b2;text-decoration:none;font-size:14px">签到机器人</a><a href="/shop" style="margin-left:14px;color:#9aa4b2;text-decoration:none;font-size:14px">商店</a>
  </nav>
  <span class="badge" id="stat">加载中…</span>
</header>
<main>
  <aside>
    <div class="row"><input id="q" placeholder="搜索玩家名 / UID" style="flex:1"><button onclick="loadPlayers()">刷新</button></div>
    <div id="plist"></div>
  </aside>
  <section>
    <div class="card">
      <div class="row" style="margin-bottom:0"><b id="who">未选择玩家</b></div>
    </div>

    <div class="page on" id="page-items">
      <div class="card">
        <h3>一键发放</h3>
        <div class="row" style="margin-bottom:0">
          <button class="primary" onclick="giveAll()">发放全部物品</button>
          <span class="tip">等价于 GM：give &lt;uid&gt; all</span>
        </div>
      </div>
      <div class="card">
        <h3>按 ID 发放</h3>
        <div class="row" style="margin-bottom:0">
          <input id="iid" placeholder="物品 ID" class="narrow">
          <input id="inum" placeholder="数量" value="1" style="width:100px">
          <button class="primary" onclick="giveOne()">发放</button>
          <span class="tip">选中玩家后生效（玩家需在线）</span>
        </div>
      </div>
      <div class="card">
        <h3>物品搜索 <span class="tip">左侧选分类，点行填入上方「按 ID 发放」</span></h3>
        <div style="display:grid;grid-template-columns:208px 1fr;gap:12px;align-items:start">
          <div class="catbox" id="icats"></div>
          <div>
            <div class="row">
              <input id="iq" placeholder="物品 ID 或名称，如 713285 / 舞蹈" style="flex:1">
              <button onclick="browseItems(1)">搜索</button>
            </div>
            <div style="max-height:50vh; overflow:auto">
              <table id="items"><thead><tr><th>ID</th><th>图标</th><th>名称</th><th>tag</th><th>品质</th></tr></thead><tbody></tbody></table>
            </div>
            <div id="ipager" style="margin-top:8px;display:flex;gap:8px;align-items:center"></div>
          </div>
        </div>
      </div>
    </div>

    <div class="page" id="page-mail">
      <div class="card">
        <h3>新玩家注册</h3>
        <div class="row" style="margin-bottom:0">
          <label style="display:flex;gap:6px;align-items:center;font-weight:400">
            <input type="checkbox" id="allowReg" style="width:auto"> 允许新玩家注册进服</label>
        </div>
        <div class="tip" style="margin-top:6px">关掉后登录器点登录会提示「新玩家注册已关闭」，已有账号照常能进。</div>
      </div>
      <div class="card">
        <h3>新玩家欢迎邮件模板 <span class="tip">新号进服自动收到这封邮件</span></h3>
        <div class="row">
          <input id="wmSender" placeholder="发件人" style="width:120px">
          <input id="wmTitle" placeholder="标题" style="flex:1">
        </div>
        <textarea id="wmContent" rows="3" placeholder="正文（支持 Unity 富文本标签）" style="width:100%"></textarea>
        <div class="row" style="margin-top:8px;margin-bottom:0">
          <span class="tip">附件（点下方图标选择，可设数量）</span>
        </div>
        <div class="pick" id="pick-wm">
          <div class="chips" id="wmChips"></div>
          <div class="row" style="margin-bottom:0">
            <select id="wmCat" onchange="pickSearch('wm')" style="width:132px"></select>
            <input id="wmQ" placeholder="搜索物品 ID 或名称，如 125 / 祈愿石" style="flex:1" oninput="pickSearch('wm')">
            <input id="wmNum" type="number" min="1" value="1" style="width:84px" title="数量">
            <button onclick="pickSearch('wm')">搜索</button>
            <button class="warn" onclick="pickClear('wm')">清空</button>
          </div>
          <div class="plist" id="wmList"></div>
          <textarea id="wmItems" style="display:none"></textarea>
        </div>
        <div class="row" style="margin-bottom:0"><button class="primary" onclick="saveSettings()">保存设置</button></div>
      </div>
      <div class="card">
        <h3>实时发送邮件 <span class="tip">标题/正文/附件留空则用上面的模板</span></h3>
        <div class="row">
          <input id="mtSender" placeholder="发件人（可空）" style="width:120px">
          <input id="mtTitle" placeholder="标题" style="flex:1">
        </div>
        <textarea id="mtContent" rows="3" placeholder="正文" style="width:100%"></textarea>
        <div class="row" style="margin-top:8px">
          <span class="tip">附件（点下方图标选择，可设数量）</span>
          <label class="tip" style="display:flex;gap:6px;align-items:center"><input type="checkbox" id="skipChk" style="width:auto"> 跳过物品校验（仅测试用，会发出配置表里不存在的 ID）</label>
        </div>
        <div class="pick" id="pick-mt">
          <div class="chips" id="mtChips"></div>
          <div class="row" style="margin-bottom:0">
            <select id="mtCat" onchange="pickSearch('mt')" style="width:132px"></select>
            <input id="mtQ" placeholder="搜索物品 ID 或名称，如 125 / 祈愿石" style="flex:1" oninput="pickSearch('mt')">
            <input id="mtNum" type="number" min="1" value="1" style="width:84px" title="数量">
            <button onclick="pickSearch('mt')">搜索</button>
            <button class="warn" onclick="pickClear('mt')">清空</button>
          </div>
          <div class="plist" id="mtList"></div>
          <textarea id="mtItems" style="display:none"></textarea>
        </div>
        <div class="row" style="margin-bottom:0">
          <button class="primary" onclick="sendMail()">发送给选中玩家</button>
          <button class="warn" onclick="blastMail()">发给全部玩家</button>
          <button onclick="loadMailList()">刷新该玩家邮件</button>
        </div>
      </div>
      <div class="card">
        <h3>该玩家现有邮件 <span class="tip" id="mailCount"></span></h3>
        <div style="max-height:34vh; overflow:auto">
          <table id="mails"><thead><tr><th>mail_id</th><th>发件人</th><th>标题</th><th>附件</th><th>时间</th></tr></thead><tbody></tbody></table>
        </div>
      </div>
    </div>

    <div id="msg"></div>
  </section>
</main>
<script>
let players = [], cur = null, token = new URLSearchParams(location.search).get('token') || '';
const H = token ? {'x-admin-token': token} : {};
const msg = (t) => { document.getElementById('msg').textContent = t; };
async function j(url, opt) {
  const r = await fetch(url, Object.assign({headers: Object.assign({'content-type':'application/json'}, H)}, opt||{}));
  return r.json();
}
function showPage(name) {
  document.querySelectorAll('.page').forEach(el => el.classList.toggle('on', el.id === 'page-' + name));
  document.getElementById('tab-items').classList.toggle('on', name === 'items');
  document.getElementById('tab-mail').classList.toggle('on', name === 'mail');
  if (name === 'mail' && cur) { loadMailList(); }
}
async function loadPlayers() {
  const d = await j('/api/players');
  if (!d.ok) { msg(d.error || '加载失败'); return; }
  players = d.players;
  document.getElementById('stat').textContent = `玩家 ${players.length} · 在线 ${d.online}`;
  const kw = (document.getElementById('q').value || '').trim().toLowerCase();
  const list = players.filter(p => !kw || String(p.uid) === kw || (p.name||'').toLowerCase().includes(kw));
  document.getElementById('plist').innerHTML = list.map(p =>
    `<div class="p" data-uid="${p.uid}" onclick="pick(${p.uid})">
       <span><span class="dot ${p.online?'on':''}"></span>${p.name || '(无名)'}</span>
       <span class="u">${p.uid}</span></div>`).join('') || '<div class="tip">没有匹配的玩家</div>';
}
let iqPage = 1, iqCat = '', IQCATS = [];
function pick(uid) {
  cur = players.find(p => p.uid === uid);
  document.getElementById('who').textContent = cur ? `已选择：${cur.name || '(无名)'} · UID ${cur.uid} · ${cur.online?'在线':'离线'}` : '未选择玩家';
  document.querySelectorAll('.p').forEach(el => el.classList.toggle('active', Number(el.dataset.uid) === uid));
  if (document.getElementById('page-mail').classList.contains('on')) { loadMailList(); }
}
async function loadItemCats() {
  const d = await j('/api/items/cats');
  if (!d.ok) { msg(d.error || '分类加载失败'); return; }
  IQCATS = d.categories || [];
  renderItemCats();
  const opts = '<option value="">全部分类</option>' + IQCATS.map(c =>
    `<option value="${escapeHtml(c.category)}">${escapeHtml(c.category)}（${c.count}）</option>`).join('');
  ['wmCat', 'mtCat'].forEach(id => { const el = document.getElementById(id); if (el) el.innerHTML = opts; });
}
function renderItemCats() {
  const total = IQCATS.reduce((n, c) => n + c.count, 0);
  let html = `<div class="cat${iqCat === '' ? ' on' : ''}" data-cat=""><span>全部分类</span><span class="n">${total}</span></div>`;
  html += IQCATS.map(c => `<div class="cat${iqCat === c.category ? ' on' : ''}${c.blocked ? ' bad' : ''}" data-cat="${escapeHtml(c.category)}"><span>${escapeHtml(c.category)}</span><span class="n">${c.count}</span></div>`).join('');
  const box = document.getElementById('icats');
  box.innerHTML = html;
  box.querySelectorAll('.cat').forEach(el => { el.onclick = () => { iqCat = el.dataset.cat || ''; renderItemCats(); browseItems(1); }; });
}
function escapeHtml(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
async function browseItems(page) {
  if (page) { iqPage = page; } else { iqPage = 1; }
  const d = await j('/api/items/browse?category=' + encodeURIComponent(iqCat)
    + '&q=' + encodeURIComponent(document.getElementById('iq').value || '')
    + '&page=' + iqPage + '&page_size=60');
  const tb = document.querySelector('#items tbody');
  if (!d.ok) { msg(d.error || '搜索失败'); return; }
  tb.innerHTML = d.items.map(it => `<tr onclick="fillItem(${it.id})">
      <td>${it.id}</td><td>${it.icon_url ? `<img src="${it.icon_url}" loading="lazy" alt="" style="width:36px;height:36px;object-fit:contain;border-radius:6px;background:#151922;vertical-align:middle" onerror="this.style.visibility='hidden'">` : ''}</td><td>${it.name || ''}</td><td>${it.tag ?? ''}</td><td>${it.quality ?? ''}</td></tr>`).join('')
    || '<tr><td colspan="5" class="tip">没有匹配物品</td></tr>';
  const pg = document.getElementById('ipager');
  pg.innerHTML = '<button ' + (d.page <= 1 ? 'disabled' : '') + ' onclick="browseItems(' + (d.page - 1) + ')">上一页</button>'
    + '<span>' + d.page + ' / ' + d.pages + ' 页（共 ' + d.total + ' 个）</span>'
    + '<button ' + (d.page >= d.pages ? 'disabled' : '') + ' onclick="browseItems(' + (d.page + 1) + ')">下一页</button>'
    + '<span class="tip">' + escapeHtml(d.category) + '</span>';
  msg('共 ' + d.total + ' 个物品，第 ' + d.page + '/' + d.pages + ' 页，本页 ' + d.items.length + ' 个');
}
let __iqT = null;
document.getElementById('iq').oninput = function () {
  clearTimeout(__iqT);
  __iqT = setTimeout(function () { browseItems(1); }, 250);
};
const PICK = { wm: [], mt: [] };
function pickRender(p) {
  const box = document.getElementById(p + 'Chips');
  if (!PICK[p].length) { box.innerHTML = '<span class="tip">还没有附件</span>'; return; }
  box.innerHTML = PICK[p].map(function (x, i) {
    return '<span class="chip">' + (x.icon ? '<img src="' + x.icon + '" alt="">' : '') +
      '<span>' + (x.name || ('#' + x.id)) + '</span><b>×' + x.num + '</b>' +
      '<button title="移除" onclick="pickDel(\\'' + p + '\\',' + i + ')">✕</button></span>';
  }).join('');
}
function pickSync(p) {
  document.getElementById(p + 'Items').value = PICK[p].map(function (x) { return x.id + ' ' + x.num; }).join('\\n');
  pickRender(p);
}
function pickResolve(p) {
  const ids = PICK[p].map(function (x) { return x.id; });
  if (!ids.length) return;
  fetch('/api/items?ids=' + ids.join(',') + '&page_size=200', { headers: H })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (!d.ok) return;
      const m = {};
      (d.items || []).forEach(function (it) { m[it.id] = it; });
      PICK[p].forEach(function (x) {
        const it = m[x.id];
        if (it) { x.name = it.name || ''; x.icon = it.icon_url || ''; }
      });
      pickRender(p);
    }).catch(function () {});
}
function pickParse(p) {
  const raw = document.getElementById(p + 'Items').value || '';
  PICK[p] = raw.split('\\n').map(function (line) {
    const t = line.trim().split(/[ \t]+/);
    if (!t[0]) return null;
    const id = Number(t[0]);
    if (!isFinite(id) || id <= 0) return null;
    return { id: id, num: Math.max(1, Number(t[1] || 1) || 1), name: '', icon: '' };
  }).filter(Boolean);
  pickRender(p);
  pickResolve(p);
}
async function pickSearch(p) {
  const qEl = document.getElementById(p + 'Q');
  const cEl = document.getElementById(p + 'Cat');
  const q = qEl.value.trim();
  const cat = cEl ? cEl.value : '';
  const box = document.getElementById(p + 'List');
  box.innerHTML = '<span class="tip" style="padding:6px">加载中…</span>';
  const d = await j('/api/items/browse?category=' + encodeURIComponent(cat)
    + '&q=' + encodeURIComponent(q) + '&page_size=60');
  if (!d.ok) { box.innerHTML = '<span class="tip" style="padding:6px">' + (d.error || '搜索失败') + '</span>'; return; }
  box.innerHTML = (d.items || []).map(function (it) {
    return '<div class="pitem" onclick="pickAdd(\\'' + p + '\\',' + it.id + ')">' +
      (it.icon_url ? '<img src="' + it.icon_url + '" loading="lazy" alt="">' : '<span style="width:30px;flex:0 0 auto"></span>') +
      '<span class="n">' + (it.name || '(未命名)') + '<div class="i">#' + it.id + '</div></span></div>';
  }).join('') || '<span class="tip" style="padding:6px">没有匹配物品</span>';
}
function pickAdd(p, id) {
  const num = Math.max(1, Number(document.getElementById(p + 'Num').value || 1) || 1);
  const hit = PICK[p].find(function (x) { return x.id === id; });
  if (hit) hit.num += num; else PICK[p].push({ id: id, num: num, name: '', icon: '' });
  pickSync(p);
  pickResolve(p);
}
function pickDel(p, i) { PICK[p].splice(i, 1); pickSync(p); }
function pickClear(p) { PICK[p] = []; pickSync(p); }
function fillItem(id) { document.getElementById('iid').value = id; }
async function giveOne() {
  if (!cur) return msg('先选玩家');
  const item = document.getElementById('iid').value.trim(), num = Number(document.getElementById('inum').value || 1);
  if (!item) return msg('先填物品 ID');
  const d = await j('/api/give', {method:'POST', body: JSON.stringify({uid: cur.uid, item, num})});
  msg(d.ok ? `已发放：uid=${d.uid} item=${d.item} x${d.num}` : ('失败：' + (d.error || '')));
}
async function giveAll() {
  if (!cur) return msg('先选玩家');
  if (!confirm(`给 ${cur.name || cur.uid} 发放全部物品？`)) return;
  const d = await j('/api/give_all', {method:'POST', body: JSON.stringify({uid: cur.uid})});
  msg(d.ok ? `已执行 give ${cur.uid} all` : ('失败：' + (d.error || '')));
}
loadPlayers(); (async function(){ await loadItemCats(); browseItems(1); pickRender('wm'); pickRender('mt'); pickSearch('wm'); pickSearch('mt'); })();
async function loadSettings() {
  const d = await j('/api/settings');
  if (!d.ok) return;
  document.getElementById('allowReg').checked = !!d.allow_register;
  const w = d.welcome_mail || {};
  document.getElementById('wmSender').value = w.sender || 'aac';
  document.getElementById('wmTitle').value = w.title || '';
  document.getElementById('wmContent').value = w.content || '';
  document.getElementById('wmItems').value = w.items_text || '';
  pickParse('wm');
}
async function saveSettings() {
  const body = {
    allow_register: document.getElementById('allowReg').checked,
    welcome_mail: {
      sender: document.getElementById('wmSender').value.trim(),
      title: document.getElementById('wmTitle').value.trim(),
      content: document.getElementById('wmContent').value,
      items_text: document.getElementById('wmItems').value
    }
  };
  const d = await j('/api/settings', {method:'POST', body: JSON.stringify(body)});
  msg(d.ok ? ('设置已保存（新玩家注册：' + (d.allow_register ? '允许' : '关闭') + '）') : ('失败：' + (d.error || '')));
}
function mailBody(uid) {
  const body = {
    title: document.getElementById('mtTitle').value.trim(),
    content: document.getElementById('mtContent').value,
    sender: document.getElementById('mtSender').value.trim(),
    items_text: document.getElementById('mtItems').value,
    skip_check: !!(document.getElementById('skipChk') && document.getElementById('skipChk').checked)
  };
  if (uid) body.uid = uid;
  return body;
}
async function loadMailList() {
  const tb = document.querySelector('#mails tbody');
  const cnt = document.getElementById('mailCount');
  if (!cur) { tb.innerHTML = ''; cnt.textContent = ''; return; }
  const d = await j('/api/mail/list?uid=' + cur.uid);
  if (!d.ok) { tb.innerHTML = '<tr><td colspan="5" class="tip">' + (d.error || '读取失败') + '</td></tr>'; return; }
  cnt.textContent = `UID ${cur.uid} 共 ${d.count || 0} 封`;
  tb.innerHTML = (d.mails || []).map(m => {
    const items = (m.items || []).map(it => it[0] + '×' + it[1]).join('，');
    const t = m.send_time ? new Date(m.send_time * 1000).toLocaleString() : '';
    return `<tr><td>${m.mail_id}</td><td>${m.sender || ''}</td><td>${m.title || ''}</td><td>${items}</td><td>${t}</td></tr>`;
  }).join('') || '<tr><td colspan="5" class="tip">该玩家暂无邮件</td></tr>';
}
async function sendMail() {
  if (!cur) return msg('先选玩家');
  const d = await j('/api/mail/send', {method:'POST', body: JSON.stringify(mailBody(cur.uid))});
  if (d.ok) { await loadMailList(); msg('已发送 mail_id=' + d.mail_id + '，该玩家现有邮件 ' + (document.getElementById('mailCount').textContent || '')); }
  else { msg('失败：' + (d.error || '')); }
}
async function blastMail() {
  if (!confirm('给全部玩家各发一封同样的邮件？')) return;
  const d = await j('/api/mail/blast', {method:'POST', body: JSON.stringify(mailBody(null))});
  msg(d.ok ? ('已发给 ' + d.sent + ' 个玩家') : ('失败：' + (d.error || '')));
}
const _t = new URLSearchParams(location.search).get('tab');
if (_t === 'mail') { showPage('mail'); }
loadSettings();

</script></body></html>
"""


def start(port: int = None):
    port = int(port or getattr(Config, "ADMIN_PORT", 8081) or 8081)
    # 预热：商店分类文件(39 个)与物品名表(8MB)首次读要 0.7s+，提前加载，页面首屏就是毫秒级
    try:
        _load_shop()
        _shop_flat()
        _load_items()
        logger.info("admin: 商店索引预热完成")
    except Exception:            # noqa: BLE001
        logger.exception("admin: 商店索引预热失败")
    logger.info("admin web on http://0.0.0.0:%s", port)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning", log_config=None)


def start_in_thread(port: int = None):
    threading.Thread(target=start, args=(port,), daemon=True, name="admin-web").start()


@app.get("/api/bot")
async def api_bot_get(request: Request):
    from utils import runtime_settings
    return JSONResponse({
        "ok": True,
        "bot_greeting": runtime_settings.bot_greeting(),
        "bot_replies": runtime_settings.bot_replies(),
        "bot_checkin_num": runtime_settings.bot_checkin_num(),
    })


@app.post("/api/bot")
async def api_bot_set(request: Request):
    from utils import runtime_settings
    try:
        body = await request.json()
    except Exception:
        body = {}
    g = body.get("bot_greeting") or {}
    text = str(g.get("text") or "")
    if len(text) > 500:
        return JSONResponse({"ok": False, "error": "消息内容太长（最多 500 字）"}, status_code=400)
    reps = []
    for it in (body.get("bot_replies") or []):
        kw = str(it.get("keyword") or "").strip()
        rp = str(it.get("reply") or "")
        if kw and rp:
            reps.append({"keyword": kw[:32], "reply": rp[:500]})
    num = body.get("bot_checkin_num")
    if num is not None and str(num).strip() != "":
        try:
            num = int(num)
        except Exception:            # noqa: BLE001
            return JSONResponse({"ok": False, "error": "签到奖励数量必须是整数"}, status_code=400)
        if num < 1 or num > 1000000:
            return JSONResponse({"ok": False, "error": "签到奖励数量必须在 1 ~ 1000000 之间"}, status_code=400)
    runtime_settings.save(bot_greeting={"enabled": bool(g.get("enabled", True)), "text": text}, bot_replies=reps)
    if num is not None and str(num).strip() != "":
        runtime_settings.save(bot_checkin_num=int(num))
    return JSONResponse({
        "ok": True,
        "bot_greeting": runtime_settings.bot_greeting(),
        "bot_replies": runtime_settings.bot_replies(),
        "bot_checkin_num": runtime_settings.bot_checkin_num(),
    })


BOT_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>签到助手 · 设置</title><style>
body{background:#12141a;color:#e6e6e6;font:14px/1.6 system-ui;margin:0;padding:24px}
h1{font-size:18px;margin:0 0 16px}.box{background:#1b1e26;border:1px solid #2a2f3a;border-radius:8px;padding:16px;max-width:760px;margin-bottom:16px}
label{display:block;margin:10px 0 6px;color:#9aa4b2}
textarea,input{background:#0f1116;color:#e6e6e6;border:1px solid #2a2f3a;border-radius:6px;padding:9px}
textarea{width:100%;height:90px}input.kw{width:180px}input.rp{width:420px}
button{background:#2f81f7;color:#fff;border:0;border-radius:6px;padding:8px 16px;cursor:pointer;margin-right:8px}
button.del{background:#8b2c2c}button.ghost{background:#30363d}
.row{display:flex;gap:8px;margin-bottom:8px;align-items:flex-start}
#st{margin-left:10px;color:#7ee787}.tip{color:#6b7280;font-size:12px}</style></head><body>
<h1>开放空间 · 签到助手</h1>
<div class="box">
<label><input type="checkbox" id="en"> 玩家上线时自动发送消息</label>
<label>上线问候内容</label><textarea id="tx"></textarea>
</div>
<div class="box">
<b>每日签到</b>
<div class="tip">玩家私聊机器人发送「签到」即可领取，每天凌晨 6 点后可再领一次。</div>
<label>每次签到发放的祈愿石数量（物品 ID 125）</label>
<input id="cnum" type="number" min="1" max="1000000" step="1" style="width:140px" value="100">
<span class="tip" id="cnumtip" style="margin-left:10px"></span>
</div>
<div class="box">
<b>关键词回复</b><div class="tip">玩家私聊机器人时，消息里包含关键词就回应对应内容（从上到下匹配，命中即停）</div>
<div id="rows" style="margin-top:12px"></div>
<button class="ghost" onclick="addRow('','')">+ 添加一条</button>
</div>
<div><button onclick="save()">保存全部</button><span id="st"></span></div>
<script>
function addRow(k,r){const d=document.createElement('div');d.className='row';
d.innerHTML='<input class="kw" placeholder="关键词，如：帮助" value="'+k.replace(/"/g,'&quot;')+'"><input class="rp" placeholder="回复内容" value="'+r.replace(/"/g,'&quot;')+'"><button class="del" onclick="this.parentNode.remove()">删除</button>';
document.getElementById('rows').appendChild(d);}
async function load(){const r=await fetch('/api/bot');const j=await r.json();
const g=j.bot_greeting||{};document.getElementById('en').checked=!!g.enabled;document.getElementById('tx').value=g.text||'';
document.getElementById('cnum').value=(j.bot_checkin_num==null?100:j.bot_checkin_num);
document.getElementById('rows').innerHTML='';((j.bot_replies)||[]).forEach(it=>addRow(it.keyword||'',it.reply||''));}
function rows(){return Array.from(document.querySelectorAll('#rows .row')).map(d=>({keyword:d.querySelector('.kw').value.trim(),reply:d.querySelector('.rp').value})).filter(x=>x.keyword&&x.reply);}
async function save(){const body={bot_greeting:{enabled:document.getElementById('en').checked,text:document.getElementById('tx').value},bot_replies:rows(),bot_checkin_num:document.getElementById('cnum').value};
const r=await fetch('/api/bot',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
const j=await r.json();document.getElementById('st').textContent=j.ok?('已保存（签到 '+j.bot_checkin_num+' 个，关键词 '+rows().length+' 条）'):('保存失败：'+(j.error||r.status));}
load();</script></body></html>"""


@app.get("/bot", response_class=HTMLResponse)
async def bot_page():
    return HTMLResponse(BOT_PAGE)


# ---------------- 商店：商品列表 + 分类定价 ----------------

_SHOP_INDEX = None
_SHOP_CATS = {}
_SHOP_LOCK = threading.Lock()


def _load_shop():
    """读 resources/shop/index.json 与各分类文件（进程内缓存）。"""
    global _SHOP_INDEX, _SHOP_CATS
    with _SHOP_LOCK:
        if _SHOP_INDEX is not None:
            return _SHOP_INDEX, _SHOP_CATS
        folder = _res_path("shop")
        idx = {"total_items": 0, "categories": []}
        cats = {}
        try:
            with open(os.path.join(folder, "index.json"), encoding="utf-8") as fp:
                idx = json.load(fp) or idx
        except Exception as exc:            # noqa: BLE001
            logger.warning("shop: load index.json failed: %s", exc)
        for entry in (idx.get("categories") or []):
            name = str(entry.get("name") or "").strip()
            fname = str(entry.get("file") or "").strip()
            if not name or not fname:
                continue
            if name.startswith("_不可发放_"):
                continue
            try:
                with open(os.path.join(folder, fname), encoding="utf-8") as fp:
                    data = json.load(fp) or {}
            except Exception as exc:            # noqa: BLE001
                logger.warning("shop: load %s failed: %s", fname, exc)
                continue
            items = data.get("items") or []
            cats[name] = {
                "category": name,
                "count": len(items),
                "sellable": bool(entry.get("shop", True)),
                "items": items,
            }
        _SHOP_INDEX, _SHOP_CATS = idx, cats
        logger.info("shop: %d categories, %d items", len(cats), sum(c["count"] for c in cats.values()))
        return _SHOP_INDEX, _SHOP_CATS


_SHOP_CATS_ALL = None


def _load_shop_all():
    """含 _不可发放_* 在内的全部分类（后台发物品/选附件用）。"""
    global _SHOP_CATS_ALL
    if _SHOP_CATS_ALL is not None:
        return _SHOP_CATS_ALL
    idx, _ = _load_shop()
    folder = _res_path("shop")
    cats = {}
    for entry in (idx.get("categories") or []):
        name = str(entry.get("name") or "").strip()
        fname = str(entry.get("file") or "").strip()
        if not name or not fname:
            continue
        try:
            with open(os.path.join(folder, fname), encoding="utf-8") as fp:
                data = json.load(fp) or {}
        except Exception as exc:            # noqa: BLE001
            logger.warning("shop: load %s failed: %s", fname, exc)
            continue
        items = data.get("items") or []
        cats[name] = {
            "category": name,
            "count": len(items),
            "blocked": name.startswith("_不可发放_"),
            "items": items,
        }
    with _SHOP_LOCK:
        if _SHOP_CATS_ALL is None:
            _SHOP_CATS_ALL = cats
    return _SHOP_CATS_ALL


_SHOP_FLAT_ALL = None


def _shop_flat_all():
    """全部分类摊平（含不可发放），带 icon_url，供 /api/items/browse 用。"""
    global _SHOP_FLAT_ALL
    if _SHOP_FLAT_ALL is not None:
        return _SHOP_FLAT_ALL
    cats = _load_shop_all()
    rows = []
    for name, c in cats.items():
        for it in c["items"]:
            iid = it.get("id")
            rows.append({
                "category": name,
                "blocked": c["blocked"],
                "id": iid,
                "name": it.get("name") or "",
                "desc": it.get("desc") or "",
                "tag": it.get("tag"),
                "quality": it.get("quality"),
                "icon_url": _icon_url(iid) if iid is not None else None,
            })
    _size = {n: c["count"] for n, c in cats.items()}
    rows.sort(key=lambda r: (1 if r["blocked"] else 0, -_size.get(r["category"], 0),
                             r["category"], r["id"] if isinstance(r["id"], int) else 0))
    with _SHOP_LOCK:
        if _SHOP_FLAT_ALL is None:
            _SHOP_FLAT_ALL = rows
            logger.info("admin: 全量物品索引 %d 行（%d 个分类）", len(rows), len(cats))
    return _SHOP_FLAT_ALL


def _shop_currency_info() -> dict:
    from utils import runtime_settings
    cid = runtime_settings.shop_currency()
    name = ""
    for row in _load_items():
        try:
            if int(row.get("id") or 0) == cid:
                name = row.get("name") or ""
                break
        except Exception:            # noqa: BLE001
            continue
    return {"id": cid, "name": name or "祈愿石"}


def _shop_payload(only_category: str = "") -> dict:
    """完整商品列表：每个商品带 price（= 所属分类定价）。"""
    from utils import runtime_settings

    _idx, cats = _load_shop()
    default = runtime_settings.shop_default_price()
    prices = runtime_settings.shop_prices()
    out, total = [], 0
    for name, c in cats.items():
        if only_category and name != only_category:
            continue
        price = prices.get(name, default)
        items = []
        for it in c["items"]:
            row = dict(it)
            row["price"] = price
            items.append(row)
        total += len(items)
        out.append({
            "category": name,
            "count": len(items),
            "price": price,
            "sellable": bool(c.get("sellable", True)),
            "items": items,
        })
    return {
        "ok": True,
        "currency": _shop_currency_info(),
        "default_price": default,
        "total_items": total,
        "categories": out,
    }


@app.get("/shop/list", response_class=HTMLResponse)
async def shop_list(request: Request, category: str = ""):
    fmt = (request.query_params.get("format") or request.query_params.get("fmt") or "").lower()
    if fmt in ("json", "1", "true"):
        return JSONResponse(_shop_payload(category))
    return HTMLResponse(SHOP_LIST_PAGE)


@app.get("/api/shop")
async def api_shop_get(all: int = 0):
    from utils import runtime_settings

    _idx, cats = _load_shop()
    default = runtime_settings.shop_default_price()
    prices = runtime_settings.shop_prices()
    # 件数按「有图标、可上架、未下架」统计，与列表页默认口径一致
    cats_off = runtime_settings.shop_cats_off()
    items_off = runtime_settings.shop_items_off()
    counts = {}
    for r in _shop_flat():
        if r["has_icon"] and int(r["id"]) not in items_off:
            counts[r["category"]] = counts.get(r["category"], 0) + 1
    qtys = runtime_settings.shop_qty()
    rows = []
    for name, c in cats.items():
        cnt = counts.get(name, 0)
        off = 1 if name in cats_off else 0
        if not cnt and not off:
            continue
        if not all and off:
            continue
        rows.append({
            "category": name,
            "count": cnt,
            "price": prices.get(name, default),
            "qty": max(1, qtys.get(name, 1)),
            "sellable": bool(c.get("sellable", True)),
            "off": off,
        })
    return JSONResponse({
        "ok": True,
        "total_items": sum(r["count"] for r in rows),
        "currency": _shop_currency_info(),
        "default_price": default,
        "default_qty": 1,
        "shop_prices": {str(k): v for k, v in prices.items()},
        "shop_qty": {str(k): v for k, v in qtys.items()},
        "cats_off": {str(k): 1 for k in cats_off},
        "items_off": {str(k): 1 for k in items_off},
        "item_prices": {str(k): v for k, v in runtime_settings.shop_item_prices().items()},
        "item_give": {str(k): 1 for k in runtime_settings.shop_give_items()},
        "item_give_off": {str(k): 1 for k in runtime_settings.shop_give_off()},
        "item_qty": {str(k): v for k, v in runtime_settings.shop_item_qty().items()},
        "categories": rows,
    })


@app.post("/api/shop/prices")
async def api_shop_prices(request: Request):
    from utils import runtime_settings

    def _int(v, name, low, high):
        try:
            n = int(v)
        except Exception:            # noqa: BLE001
            raise ValueError("%s 必须是整数" % name)
        if n < low or n > high:
            raise ValueError("%s 超出范围：%s" % (name, n))
        return n

    try:
        body = await request.json()
    except Exception:            # noqa: BLE001
        body = {}
    try:
        prices = {}
        for k, v in (body.get("prices") or {}).items():
            prices[str(k)] = _int(v, "分类价格", 0, 10 ** 9)
        qty = {}
        for k, v in (body.get("qty") or {}).items():
            qty[str(k)] = _int(v, "分类每份数量", 1, 10 ** 6)
        item_prices = {}
        for k, v in (body.get("item_prices") or {}).items():
            if not str(k).strip().isdigit():
                continue
            item_prices[str(int(k))] = _int(v, "单品价格", 0, 10 ** 9)
        item_qty = {}
        for k, v in (body.get("item_qty") or {}).items():
            if not str(k).strip().isdigit():
                continue
            item_qty[str(int(k))] = _int(v, "单品每份数量", 1, 10 ** 6)
        cats_off = {}
        for k in (body.get("cats_off") or []):
            name = str(k).strip()
            if name:
                cats_off[name] = 1
        give = {}
        for k in (body.get("give") or []):
            try:
                give[str(int(k))] = 1
            except Exception:            # noqa: BLE001
                continue
        give_off = {}
        for k in (body.get("give_off") or []):
            try:
                give_off[str(int(k))] = 1
            except Exception:            # noqa: BLE001
                continue
        items_off = {}
        for k in (body.get("items_off") or []):
            kk = str(k).strip()
            if kk.isdigit():
                items_off[str(int(kk))] = 1
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    runtime_settings.save(shop_prices=prices, shop_qty=qty,
                          shop_item_prices=item_prices, shop_item_qty=item_qty,
                          shop_cats_off=cats_off, shop_items_off=items_off,
                          shop_give=give, shop_give_off=give_off)
    try:
        from utils import bot_shop
        bot_shop.reload()
    except Exception:            # noqa: BLE001
        pass
    return JSONResponse({
        "ok": True,
        "prices": runtime_settings.shop_prices(),
        "qty": runtime_settings.shop_qty(),
        "item_prices": {str(k): v for k, v in runtime_settings.shop_item_prices().items()},
        "item_qty": {str(k): v for k, v in runtime_settings.shop_item_qty().items()},
    })


SHOP_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>商店定价 · 开放空间</title>
<style>
:root{--bg:#0e1015;--card:#171a21;--line:#2a2f3a;--txt:#e8ecf3;--dim:#8b94a6;--acc:#2f6fed;--ok:#3fbf7f;--warn:#f0b429;--bad:#e05561}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.6 system-ui,"Microsoft YaHei",sans-serif}
a{color:#79a8ff;text-decoration:none}
header{display:flex;align-items:center;gap:14px;padding:14px 22px;border-bottom:1px solid var(--line);background:#12141a;position:sticky;top:0;z-index:5}
header h1{font-size:16px;margin:0;font-weight:600;letter-spacing:.3px}
header .meta{color:var(--dim);font-size:12px}
header .sp{flex:1}
.wrap{display:grid;grid-template-columns:276px 1fr;gap:16px;padding:16px 22px 96px}
aside{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;align-self:start;position:sticky;top:74px}
aside .hd{padding:10px 12px;border-bottom:1px solid var(--line);display:flex;gap:8px}
aside input{width:100%;background:#0f1116;color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:7px 10px;font-size:13px}
.cats{max-height:calc(100vh - 160px);overflow:auto;padding:6px}
.cat{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;border-radius:8px;cursor:pointer;color:#c9d2e0}
.cat:hover{background:#1f2430}
.cat.on{background:var(--acc);color:#fff}
.cat.off{opacity:.5}
.cat .n{color:inherit;opacity:.75;font-size:12px;white-space:nowrap}
.cat .nr{display:flex;align-items:center;gap:6px}
.tag-off{background:#3a2027;color:#ff8d96;border:1px solid #5c2b33;border-radius:6px;padding:0 5px;font-size:11px;line-height:17px}
main{min-width:0}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:14px}
.card h2{margin:0 0 4px;font-size:15px;display:flex;align-items:center;gap:10px}
.card .sub{color:var(--dim);font-size:12px;margin-bottom:12px}
.row{display:flex;gap:14px;flex-wrap:wrap;align-items:flex-end}
.field{display:flex;flex-direction:column;gap:6px}
.field label{color:var(--dim);font-size:12px}
.field input{width:170px;background:#0f1116;color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:13px}
.field input:focus{border-color:var(--acc);outline:none}
.hint{color:#6f7a8d;font-size:12px;margin-top:10px}
.badge{display:inline-flex;align-items:center;gap:6px;background:#12161e;border:1px solid var(--line);border-radius:999px;padding:3px 10px;font-size:12px;color:#b8c2d2}
.badge b{color:var(--ok);font-weight:600}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:6px 0 12px}
.toolbar input[type=text]{flex:1;min-width:200px;background:#0f1116;color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
.toolbar label{display:flex;gap:6px;align-items:center;color:var(--dim);font-size:12px;white-space:nowrap}
button{background:var(--acc);color:#fff;border:0;border-radius:8px;padding:8px 14px;cursor:pointer;font-size:13px}
button.ghost{background:#222836;color:#cfd7e5}
button.danger{background:#7d2b33;color:#ffd7da}
button:disabled{opacity:.45;cursor:not-allowed}
table{width:100%;border-collapse:collapse}
th,td{padding:9px 10px;border-bottom:1px solid #232833;font-size:13px;text-align:left}
th{color:var(--dim);font-weight:500;font-size:12px;background:#12151c;position:sticky;top:0}
td.r,th.r{text-align:right}
td.c,th.c{text-align:center}
tr:hover td{background:#1a1f28}
tr.row-off td{opacity:.55}
.it input[type=number]{width:104px;background:#0f1116;color:var(--txt);border:1px solid var(--line);border-radius:6px;padding:5px 8px;font-size:12px}
.it input::placeholder{color:#4f5866}
.pager{display:flex;gap:8px;align-items:center;justify-content:flex-end;padding-top:10px;color:var(--dim);font-size:12px}
footer{position:fixed;left:0;right:0;bottom:0;background:#12141a;border-top:1px solid var(--line);padding:10px 22px;display:flex;gap:12px;align-items:center;z-index:6}
footer .dirty{color:var(--warn);font-size:12px}
footer .sp{flex:1}
#toast{position:fixed;left:50%;bottom:78px;transform:translateX(-50%) translateY(8px);background:#232a38;border:1px solid var(--line);color:#dfe6f1;padding:10px 16px;border-radius:10px;opacity:0;transition:.18s;font-size:13px;z-index:9}
#toast.on{opacity:1;transform:translateX(-50%) translateY(0)}
.empty{color:var(--dim);padding:26px 6px;text-align:center}
.sw{position:relative;display:inline-block;width:38px;height:21px;vertical-align:middle}
.sw input{opacity:0;width:0;height:0}
.sw .tr{position:absolute;inset:0;background:#39404e;border-radius:999px;transition:.15s;cursor:pointer}
.sw .tr:before{content:"";position:absolute;width:15px;height:15px;left:3px;top:3px;background:#fff;border-radius:50%;transition:.15s}
.sw input:checked + .tr{background:var(--ok)}
.sw input:checked + .tr:before{transform:translateX(17px)}
.sw input:disabled + .tr{opacity:.45;cursor:not-allowed}
</style></head><body>
<header>
  <h1>商店定价</h1>
  <span class="meta" id="meta"></span>
  <span class="sp"></span>
  <a href="/shop/list" target="_blank">商品清单 ↗</a>
  <a href="/" target="_blank">后台首页 ↗</a>
</header>

<div class="wrap">
  <aside>
    <div class="hd"><input id="qcat" placeholder="搜索分类" autocomplete="off"></div>
    <div class="cats" id="cats"><div class="empty">加载中…</div></div>
  </aside>

  <main>
    <div class="card" id="editor">
      <h2 id="ctitle">选择一个分类</h2>
      <div class="sub" id="csub">左侧点分类即可改价</div>
      <div class="row">
        <div class="field"><label>分类单价（祈愿石 / 1 份）</label><input id="cprice" inputmode="numeric" placeholder="跟随默认"></div>
        <div class="field"><label>每份数量（买 1 份给几个）</label><input id="cqty" inputmode="numeric" placeholder="跟随默认"></div>
        <div class="field"><label>清空</label><button class="ghost" id="cclear">恢复默认</button></div>
        <div class="field"><label>分类上下架</label><button id="ctoggle">下架该分类</button></div>
      </div>
      <div class="hint" id="ceff"></div>
    </div>

    <div class="card">
      <h2>单品覆盖 <span class="badge" id="cstate">—</span></h2>
      <div class="sub">留空 = 跟随分类价；右侧开关关掉 = 单品下架（玩家看不到、也兑换不了）。</div>
      <div class="toolbar">
        <input type="text" id="q" placeholder="搜索商品名 / 物品 ID（输入即搜）" autocomplete="off">
        <label><input type="checkbox" id="onlyset"> 只看已单独设置</label>
        <button class="ghost" id="ballon">本分类全部上架</button>
        <button class="ghost" id="balloff">本分类全部下架</button>
        <span class="badge" id="sum">—</span>
      </div>
      <div id="items"><div class="empty">请先在左侧选择分类</div></div>
      <div class="pager">
        <button class="ghost" id="bprev">上一页</button>
        <span id="pinfo">—</span>
        <button class="ghost" id="bnext">下一页</button>
      </div>
    </div>
  </main>
</div>

<footer>
  <button id="save">保存全部</button>
  <button class="ghost" id="reset">放弃未保存改动</button>
  <span class="dirty" id="dirty"></span>
  <span class="sp"></span>
  <span class="meta" id="cur"></span>
</footer>
<div id="toast"></div>

<script>
var TK=(function(){var m=location.search.match(/[?&]token=([^&]+)/);return m?("token="+m[1]):"";})();
function api(u){return fetch(u+(u.indexOf("?")>=0?"&":"?")+TK,{cache:"no-store"}).then(function(r){return r.json();});}
function h(s){return String(s==null?"":s).replace(/[&<>"]/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c];});}
function num(v){var n=parseInt(v,10);return (isNaN(n)||n<0)?null:n;}
function toast(t){var d=document.getElementById("toast");d.textContent=t;d.classList.add("on");clearTimeout(window.__t);window.__t=setTimeout(function(){d.classList.remove("on");},2400);}

var CUR={default_price:100,default_qty:1,currency:{id:125,name:"祈愿石"}};
var CATS=[],SEL=null;
var P={},Q={},IP={},IQ={},GIVE={},GOFF={};        // 编辑态：分类价 / 分类份数 / 单品价 / 单品份数
var COFF={},IOFF={};              // 编辑态：下架分类 / 下架单品
var BASE={P:{},Q:{},IP:{},IQ:{},COFF:{},IOFF:{},GIVE:{},GOFF:{}};
var PAGE=1,PSIZE=50,PAGES=1,TOTAL=0,KW="",ONLYSET=false;

function clone(o){return JSON.parse(JSON.stringify(o||{}));}
function keyCount(){
  var sets={P:P,Q:Q,IP:IP,IQ:IQ,COFF:COFF,IOFF:IOFF,GIVE:GIVE,GOFF:GOFF},b={P:BASE.P,Q:BASE.Q,IP:BASE.IP,IQ:BASE.IQ,COFF:BASE.COFF,IOFF:BASE.IOFF,GIVE:BASE.GIVE,GOFF:BASE.GOFF};
  var n=0,k,j,keys;
  for(k in sets){keys={};for(j in sets[k])keys[j]=1;for(j in b[k])keys[j]=1;
    for(j in keys)if(String(sets[k][j])!==String(b[k][j]))n++;}
  return n;
}
function refreshDirty(){
  var n=keyCount();
  document.getElementById("dirty").textContent=n?("未保存 "+n+" 项"):"";
}
function refreshCatState(){
  if(!SEL){document.getElementById("cstate").textContent="—";return;}
  var cate=null,i;
  for(i=0;i<CATS.length;i++)if(CATS[i].category===SEL)cate=CATS[i];
  var isOff=!!COFF[SEL];
  document.getElementById("cstate").innerHTML=isOff?'<span style="color:#ff8d96">该分类已下架</span>':'<span style="color:#3fbf7f">该分类上架中</span>'+(cate?(" · 可售 "+cate.count+" 件"):"");
  var b=document.getElementById("ctoggle");
  b.textContent=isOff?"上架该分类":"下架该分类";
  b.className=isOff?"":"danger";
  b.style.background=isOff?"var(--ok)":"#7d2b33";
}

function effPrice(cat,id){
  if(id!=null&&IP[id]!=null)return IP[id];
  if(P[cat]!=null)return P[cat];
  return CUR.default_price;
}
function effQty(cat,id){
  if(id!=null&&IQ[id]!=null)return IQ[id];
  if(Q[cat]!=null)return Q[cat];
  return CUR.default_qty||1;
}

function renderCats(){
  var kw=document.getElementById("qcat").value.trim().toLowerCase();
  var html="",shown=0;
  for(var i=0;i<CATS.length;i++){
    var c=CATS[i];
    if(kw&&c.category.toLowerCase().indexOf(kw)<0)continue;
    shown++;
    var off=!!COFF[c.category];
    html+="<div class=\\"cat"+(SEL===c.category?" on":"")+(off?" off":"")+"\\" data-cat=\\""+h(c.category)+"\\">"
        +"<span>"+h(c.category)+"</span><span class=\\"nr\\">"
        +(off?"<span class=\\"tag-off\\">下架</span>":"")
        +"<span class=\\"n\\">"+c.count+"</span></span></div>";
  }
  document.getElementById("cats").innerHTML=shown?html:"<div class=\\"empty\\">没有匹配的分类</div>";
  var els=document.querySelectorAll("#cats .cat");
  for(var k=0;k<els.length;k++)els[k].onclick=function(){pick(this.getAttribute("data-cat"));};
}

function pick(cat){
  SEL=cat;renderCats();
  document.getElementById("ctitle").textContent=cat;
  document.getElementById("csub").textContent="该分类共 "+(function(){var i;for(i=0;i<CATS.length;i++)if(CATS[i].category===cat)return CATS[i].count;return 0;})()+" 件可售商品";
  document.getElementById("cprice").value=(P[cat]==null?"":P[cat]);
  document.getElementById("cqty").value=(Q[cat]==null?"":Q[cat]);
  document.getElementById("cprice").placeholder="默认 "+CUR.default_price;
  document.getElementById("cqty").placeholder="默认 "+(CUR.default_qty||1);
  var off=!!COFF[cat];
  document.getElementById("ceff").innerHTML="生效价：<b>"+effPrice(cat,null)+"</b> "+h(CUR.currency.name)+" / 份，每份 <b>"+effQty(cat,null)+"</b> 个"
    +(off?"　<span style=\\"color:#ff8d96\\">（分类已下架，玩家不可见）</span>":"");
  refreshCatState();
  PAGE=1;loadItems();
}

function loadItems(){
  if(!SEL){document.getElementById("items").innerHTML="<div class=\\"empty\\">请先在左侧选择分类</div>";return;}
  var u="/api/shop/items?category="+encodeURIComponent(SEL)+"&page="+PAGE+"&page_size="+PSIZE+"&icon_only=0&include_off=1";
  if(KW)u+="&q="+encodeURIComponent(KW);
  document.getElementById("items").innerHTML="<div class=\\"empty\\">加载中…</div>";
  api(u).then(function(j){
    if(j.ok===false){document.getElementById("items").innerHTML="<div class=\\"empty\\">"+h(j.error||"加载失败")+"</div>";return;}
    TOTAL=j.total||0;PAGES=j.pages||1;PAGE=j.page||1;
    var rows=(j.items||[]).filter(function(it){return !ONLYSET||(IP[it.id]!=null||IQ[it.id]!=null);});
    var html="<table><thead><tr><th style=\\"width:76px\\">ID</th><th style=\\"width:56px\\">图标</th><th>名称</th>"
      +"<th class=\\"r\\" style=\\"width:110px\\">生效单价</th><th class=\\"r\\" style=\\"width:88px\\">生效每份</th>"
      +"<th class=\\"r\\" style=\\"width:126px\\">单独单价</th><th class=\\"r\\" style=\\"width:126px\\">单独每份</th>"
      +"<th class=\\"c\\" style=\\"width:70px\\">直发</th><th>上架</th><th style=\\"width:66px\\"></th></tr></thead><tbody>";
    for(var i=0;i<rows.length;i++){
      var it=rows[i],off=!!IOFF[it.id];
      html+="<tr class=\\"it"+(off?" row-off":"")+"\\"><td>"+it.id+"</td>"
        +"<td>"+(it.icon_url?"<img src=\\""+h(it.icon_url)+"\\" loading=\\"lazy\\" alt=\\"\\" style=\\"width:32px;height:32px;object-fit:contain;border-radius:6px;background:#151922;vertical-align:middle\\" onerror=\\"this.style.visibility='hidden'\\">":"")+"</td>"
        +"<td>"+h(it.name)+"</td>"
        +"<td class=\\"r\\">"+effPrice(SEL,it.id)+"</td><td class=\\"r\\">"+effQty(SEL,it.id)+"</td>"
        +"<td class=\\"r\\"><input type=\\"number\\" min=\\"0\\" data-id=\\""+it.id+"\\" data-k=\\"p\\" value=\\""+(IP[it.id]==null?"":IP[it.id])+"\\" placeholder=\\"—\\"></td>"
        +"<td class=\\"r\\"><input type=\\"number\\" min=\\"1\\" data-id=\\""+it.id+"\\" data-k=\\"q\\" value=\\""+(IQ[it.id]==null?"":IQ[it.id])+"\\" placeholder=\\"—\\"></td>"
        +'<td class="c"><label class="sw" title="开启后用 give 直接发放；关掉则发到邮箱"><input type="checkbox" data-give="'+it.id+'"'+(it.give?" checked":"")+'><span class="tr"></span></label></td>'
        +"<td class=\\"c\\"><label class=\\"sw\\"><input type=\\"checkbox\\" data-on=\\""+it.id+"\\""+(off?"":" checked")+"><span class=\\"tr\\"></span></label></td>"
        +"<td class=\\"r\\"><button class=\\"ghost\\" data-clear=\\""+it.id+"\\" style=\\"padding:5px 8px;white-space:nowrap\\">清空</button></td></tr>";
    }
    html+="</tbody></table>";
    document.getElementById("items").innerHTML=html;
    bindItemInputs();
    document.getElementById("pinfo").textContent="第 "+PAGE+" / "+PAGES+" 页 · 共 "+TOTAL+" 件"+(ONLYSET?"（已按单独设置过滤）":"");
    document.getElementById("bprev").disabled=PAGE<=1;
    document.getElementById("bnext").disabled=PAGE>=PAGES;
    document.getElementById("sum").innerHTML="共 <b>"+TOTAL+"</b> 件 · 单独设价 <b>"+Object.keys(IP).length+"</b> · 单独设量 <b>"+Object.keys(IQ).length+"</b> · 已下架 <b>"+Object.keys(IOFF).length+"</b> 件 · 直发 <b>"+Object.keys(GIVE).length+"</b> 件";
  });
}

function bindItemInputs(){
  var els=document.querySelectorAll("#items input[type=number]");
  for(var i=0;i<els.length;i++){
    els[i].oninput=function(){
      var id=parseInt(this.getAttribute("data-id"),10),k=this.getAttribute("data-k"),v=this.value.trim();
      if(v===""){ delete (k==="p"?IP:IQ)[id]; }
      else { var n=num(v); if(n==null){this.value="";return;} (k==="p"?IP:IQ)[id]=n; }
      refreshDirty();
    };
  }
  var sw=document.querySelectorAll("#items input[data-on]");
  for(var s=0;s<sw.length;s++){
    sw[s].onchange=function(){
      var id=parseInt(this.getAttribute("data-on"),10);
      if(this.checked)delete IOFF[id]; else IOFF[id]=1;
      refreshDirty();loadItems();
    };
  }
  var gv=document.querySelectorAll("#items input[data-give]");
  for(var g=0;g<gv.length;g++){
    gv[g].onchange=function(){
      var id=parseInt(this.getAttribute("data-give"),10);
      if(this.checked){GIVE[id]=1;delete GOFF[id];} else {delete GIVE[id];GOFF[id]=1;}
      refreshDirty();
    };
  }
  var cs=document.querySelectorAll("#items [data-clear]");
  for(var j=0;j<cs.length;j++){
    cs[j].onclick=function(){
      var id=parseInt(this.getAttribute("data-clear"),10);
      delete IP[id];delete IQ[id];refreshDirty();loadItems();
    };
  }
}

document.getElementById("qcat").oninput=renderCats;
var __t=null;
document.getElementById("q").oninput=function(){
  var v=this.value.trim();clearTimeout(__t);
  __t=setTimeout(function(){KW=v;PAGE=1;loadItems();},250);
};
document.getElementById("onlyset").onchange=function(){ONLYSET=this.checked;loadItems();};
document.getElementById("bprev").onclick=function(){if(PAGE>1){PAGE--;loadItems();}};
document.getElementById("bnext").onclick=function(){if(PAGE<PAGES){PAGE++;loadItems();}};

function refreshCatLive(){
  if(!SEL)return;
  var off=!!COFF[SEL];
  document.getElementById("ceff").innerHTML="生效价：<b>"+effPrice(SEL,null)+"</b> "+h(CUR.currency.name)+" / 份，每份 <b>"+effQty(SEL,null)+"</b> 个"
    +(off?"　<span style=\\"color:#ff8d96\\">（分类已下架，玩家不可见）</span>":"");
  refreshCatState();
}
document.getElementById("cprice").oninput=function(){
  var v=this.value.trim();
  if(v==="")delete P[SEL]; else {var n=num(v); if(n==null){this.value="";return;} P[SEL]=n;}
  refreshDirty();refreshCatLive();
};
document.getElementById("cqty").oninput=function(){
  var v=this.value.trim();
  if(v==="")delete Q[SEL]; else {var n=num(v); if(n==null||n<1){this.value="";return;} Q[SEL]=n;}
  refreshDirty();refreshCatLive();
};
document.getElementById("cclear").onclick=function(){
  if(!SEL)return;
  delete P[SEL];delete Q[SEL];
  document.getElementById("cprice").value="";document.getElementById("cqty").value="";
  refreshDirty();refreshCatLive();
};
document.getElementById("ctoggle").onclick=function(){
  if(!SEL)return;
  if(COFF[SEL])delete COFF[SEL]; else COFF[SEL]=1;
  refreshDirty();renderCats();refreshCatLive();
};
document.getElementById("balloff").onclick=function(){
  if(!SEL)return;
  var cs=document.querySelectorAll("#items input[data-on]:checked");
  for(var i=0;i<cs.length;i++){IOFF[parseInt(cs[i].getAttribute("data-on"),10)]=1;}
  if(!cs.length)toast("本页没有可下架的商品");
  refreshDirty();loadItems();
};
document.getElementById("ballon").onclick=function(){
  if(!SEL)return;
  var cs=document.querySelectorAll("#items input[data-on]");
  var n=0;
  for(var i=0;i<cs.length;i++){var id=parseInt(cs[i].getAttribute("data-on"),10);if(IOFF[id]){delete IOFF[id];n++;}}
  if(!n)toast("本页没有已下架的商品");
  refreshDirty();loadItems();
};

document.getElementById("save").onclick=function(){
  var btn=this;btn.disabled=true;
  var payload={prices:P,qty:Q,item_prices:IP,item_qty:IQ,
               cats_off:Object.keys(COFF),items_off:Object.keys(IOFF),give:Object.keys(GIVE),give_off:Object.keys(GOFF)};
  fetch("/api/shop/prices"+(TK?("?"+TK):""),{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify(payload)})
  .then(function(r){return r.json().then(function(j){return {s:r.status,j:j};});})
  .then(function(o){
    btn.disabled=false;
    if(o.s!==200||o.j.ok===false){toast("保存失败："+(o.j.error||o.s));return;}
    BASE={P:clone(P),Q:clone(Q),IP:clone(IP),IQ:clone(IQ),COFF:clone(COFF),IOFF:clone(IOFF),GIVE:clone(GIVE)};
    refreshDirty();toast("已保存");loadItems();
  }).catch(function(e){btn.disabled=false;toast("保存失败："+e);});
};

document.getElementById("reset").onclick=function(){
  P=clone(BASE.P);Q=clone(BASE.Q);IP=clone(BASE.IP);IQ=clone(BASE.IQ);
  COFF=clone(BASE.COFF);IOFF=clone(BASE.IOFF);GIVE=clone(BASE.GIVE);GOFF=clone(BASE.GOFF);
  refreshDirty();renderCats();
  if(SEL)pick(SEL);else document.getElementById("cats").innerHTML="";
  toast("已放弃未保存的改动");
};

function boot(){
  api("/api/shop?all=1").then(function(j){
    if(j.ok===false){document.body.innerHTML="<div style=\\"padding:40px;color:#f88\\">需要登录后台</div>";return;}
    CUR={default_price:j.default_price,default_qty:j.default_qty||1,currency:j.currency||{id:0,name:"货币"}};
    CATS=(j.categories||[]).map(function(c){return {category:c.category,count:c.count,price:c.price,qty:c.qty,off:c.off};});
    P=clone(j.shop_prices||{});Q=clone(j.shop_qty||{});
    IP=clone(j.item_prices||{});IQ=clone(j.item_qty||{});
    COFF=clone(j.cats_off||{});IOFF=clone(j.items_off||{});GIVE=clone(j.item_give||{});GOFF=clone(j.item_give_off||{});
    BASE={P:clone(j.shop_prices||{}),Q:clone(j.shop_qty||{}),IP:clone(j.item_prices||{}),
          IQ:clone(j.item_qty||{}),COFF:clone(j.cats_off||{}),IOFF:clone(j.items_off||{}),GIVE:clone(j.item_give||{}),GOFF:clone(j.item_give_off||{})};
    document.getElementById("meta").textContent="分类 "+CATS.length+" 个 · 已下架 "+Object.keys(COFF).length+" 个";
    document.getElementById("cur").textContent="货币："+CUR.currency.name+"（ID "+CUR.currency.id+"）· 默认 "+CUR.default_price+" / 份";
    renderCats();refreshDirty();
    if(CATS.length)pick(CATS[0].category);
  });
}
boot();
</script></body></html>
"""


_SHOP_FLAT = None


def _icon_exists(cat, item_id):
    """该商品是否有导出好的图标（.webp 优先，兼容未压缩的 .png）。"""
    base = os.path.join(_SHOP_IMG_DIR, str(cat))
    for ext in (".webp", ".png"):
        try:
            if os.path.exists(os.path.join(base, "%d%s" % (int(item_id), ext))):
                return True
        except Exception:            # noqa: BLE001
            return False
    return False


def _shop_flat():
    """把分类摊平成一条记录列表（进程内缓存，供分页/搜索）。"""
    global _SHOP_FLAT
    _idx, cats = _load_shop()
    with _SHOP_LOCK:
        if _SHOP_FLAT is not None:
            return _SHOP_FLAT
        rows = []
        for name, c in cats.items():
            for it in c["items"]:
                iid = it.get("id")
                rows.append({
                    "category": name,
                    "id": iid,
                    "name": it.get("name") or "",
                    "desc": it.get("desc") or "",
                    "tag": it.get("tag"),
                    "quality": it.get("quality"),
                    "icon": it.get("icon"),
                    "icon_url": _icon_url(iid) if iid is not None else None,
                    "has_icon": _icon_exists(name, iid) if iid is not None else False,
                })
        _SHOP_FLAT = rows
        logger.info("shop: flat index %d rows (%d with icon)",
                    len(rows), sum(1 for r in rows if r["has_icon"]))
        return _SHOP_FLAT


@app.get("/api/shop/items")
async def api_shop_items(category: str = "", q: str = "", page: int = 1, page_size: int = 60,
                         icon_only: int = 1, include_off: int = 0):
    """分页取商品（服务端筛选+切片），单页返回几十条，页面不再拉 1.7MB。"""
    from utils import runtime_settings

    rows = _shop_flat()
    cats_off = runtime_settings.shop_cats_off()
    items_off = runtime_settings.shop_items_off()
    if not include_off:
        rows = [r for r in rows
                if r["category"] not in cats_off and int(r["id"]) not in items_off]
    if icon_only:
        rows = [r for r in rows if r["has_icon"]]
    cat = (category or "").strip()
    if cat and cat not in ("全部", "all", "*"):
        rows = [r for r in rows if r["category"] == cat]
    kw = (q or "").strip().lower()
    if kw:
        rows = [r for r in rows
                if kw in str(r["name"]).lower() or kw in str(r["id"])]
    total = len(rows)
    size = max(1, min(int(page_size or 60), 500))
    pages = max(1, (total + size - 1) // size)
    try:
        page = int(page or 1)
    except Exception:            # noqa: BLE001
        page = 1
    page = max(1, min(page, pages))
    start = (page - 1) * size

    ip = runtime_settings.shop_item_prices()
    iq = runtime_settings.shop_item_qty()
    give_items = runtime_settings.shop_give_items()
    give_off = runtime_settings.shop_give_off()
    items = []
    for r in rows[start:start + size]:
        row = dict(r)
        try:
            iid = int(r["id"])
        except Exception:            # noqa: BLE001
            iid = 0
        row["price"] = runtime_settings.shop_price_for(r["category"], iid)
        row["qty"] = runtime_settings.shop_qty_for(r["category"], iid)
        row["own_price"] = ip.get(iid)
        row["own_qty"] = iq.get(iid)
        row["off"] = 1 if (r["category"] in cats_off or iid in items_off) else 0
        try:
            is_char = 1 if _item_mgr._is_character_item(iid) else 0
        except Exception:            # noqa: BLE001
            is_char = 0
        row["once"] = is_char        # 真角色：唯一，只能兑换一次
        if iid in give_items:
            row["give"] = 1
        elif iid in give_off:
            row["give"] = 0          # 后台把角色改成邮件发货
        else:
            row["give"] = is_char    # 角色默认直发，其它默认邮件
        items.append(row)

    return JSONResponse({
        "ok": True,
        "total": total,
        "page": page,
        "pages": pages,
        "page_size": size,
        "currency": _shop_currency_info(),
        "items": items,
    })


SHOP_LIST_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>商店 · 商品列表</title><style>
body{background:#12141a;color:#e6e6e6;font:14px/1.6 system-ui;margin:0;padding:20px}
h1{font-size:18px;margin:0 0 6px}
.wrap{display:flex;gap:16px;align-items:flex-start;margin-top:12px}
.side{width:200px;flex:none;background:#1b1e26;border:1px solid #2a2f3a;border-radius:8px;padding:8px;max-height:74vh;overflow:auto}
.c{padding:5px 9px;border-radius:5px;cursor:pointer;color:#b8c0cc;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.c:hover{background:#242a35}.c.on{background:#2f6fed;color:#fff}
.main{flex:1;min-width:0;background:#1b1e26;border:1px solid #2a2f3a;border-radius:8px;padding:12px}
.bar{display:flex;gap:10px;align-items:center;margin-bottom:8px}
input#q{flex:1;background:#0f1116;color:#e6e6e6;border:1px solid #2a2f3a;border-radius:6px;padding:7px 10px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:6px 8px;border-bottom:1px solid #232833;text-align:left;vertical-align:top}
th{color:#8a93a6;font-weight:500;background:#1b1e26}
td.d{color:#94a0b0;max-width:560px}
.p{color:#ffd479;text-align:right;white-space:nowrap}
.tip{color:#6b7280;font-size:12px}a{color:#6ea8fe}
.pager{display:flex;gap:8px;align-items:center;margin-top:10px;flex-wrap:wrap}
.pager button{background:#242a35;color:#cdd4de;border:1px solid #2f3745;border-radius:6px;padding:6px 12px;cursor:pointer}
.pager button:disabled{opacity:.4;cursor:default}
.pager select{background:#0f1116;color:#e6e6e6;border:1px solid #2a2f3a;border-radius:6px;padding:6px}
#load{color:#8a93a6;font-size:12px;min-height:18px}
.buy{background:#2f6fed;color:#fff;border:0;border-radius:6px;padding:5px 10px;cursor:pointer;font-size:12px;white-space:nowrap}
.buy:active{background:#255ecb}
td.act{white-space:nowrap}
span.once{display:inline-block;margin-right:6px;padding:2px 7px;border-radius:9px;background:#fff3d6;color:#a06a1a;font-size:11px;font-weight:700}
td.d{min-width:200px}
input.qty{width:46px;margin-right:5px;background:#0f1116;color:#e6e6e6;border:1px solid #2a2f3a;border-radius:6px;padding:4px 4px;text-align:center;font-size:12px}
th.r,td.p,td.q{text-align:right;padding-right:14px}
td.q{color:#7ee787;white-space:nowrap}
#toast{position:fixed;left:50%;bottom:26px;transform:translateX(-50%) translateY(10px);background:#2f6fed;color:#fff;padding:10px 16px;border-radius:8px;opacity:0;pointer-events:none;transition:.18s;font-size:13px;z-index:9;max-width:88vw}
#toast.on{opacity:1;transform:translateX(-50%) translateY(0)}
img.ico{width:46px;height:46px;object-fit:contain;border-radius:8px;background:#0f1116;border:1px solid #262c38;display:block}
</style></head><body>
<h1>开放空间 · 商品列表</h1>
<div class="tip">点右侧「<b>兑换</b>」复制指令，粘贴到游戏内「签到助手」发送即可<span id="curtip"></span></div>
<div class="wrap">
 <div class="side"><div id="cats"></div></div>
 <div class="main">
  <div class="bar"><input id="q" placeholder="搜索商品名 / 物品 ID（输入即搜）"><label class="tip" style="display:flex;gap:6px;align-items:center;white-space:nowrap"><input type="checkbox" id="onlyIcon" checked>仅显示有图标商品</label><span class="tip" id="sum"></span></div>
  <table><thead><tr><th style="width:90px">ID</th><th style="width:76px">图标</th><th style="width:210px">名称</th><th style="min-width:200px">描述</th><th style="width:56px">品质</th><th class="r" style="width:80px">单价</th><th class="r" style="width:70px">每份</th><th style="width:140px">份数 / 兑换</th></tr></thead>
  <tbody id="rows"></tbody></table>
  <div class="pager">
    <button id="bfirst" onclick="go(1)">首页</button>
    <button id="bprev" onclick="go(P-1)">上一页</button>
    <span class="tip" id="pinfo">-</span>
    <button id="bnext" onclick="go(P+1)">下一页</button>
    <button id="blast" onclick="go(PG)">末页</button>
    <select id="size">
      <option value="30">每页 30</option>
      <option value="60" selected>每页 60</option>
      <option value="120">每页 120</option>
      <option value="200">每页 200</option>
    </select>
  </div>
  <div id="load"></div>
 </div>
</div>
<div id="toast"></div>
<script>
let CUR='全部',Q='',P=1,PG=1,SIZE=60,REQ=0,ONLY=1;
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(m){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m];});}
async function boot(){
 const r=await fetch('/api/shop');const m=await r.json();

 const box=document.getElementById('cats');box.innerHTML='';
 const a=document.createElement('div');a.className='c on';a.textContent='全部（'+m.total_items+'）';
 a.onclick=function(){pick('全部',a);};box.appendChild(a);
 const want=(new URLSearchParams(location.search).get('cat')||'').trim();
 let hit=null;
 (m.categories||[]).forEach(function(c){
  const d=document.createElement('div');d.className='c';d.textContent=c.category+'（'+c.count+'）';
  d.onclick=function(){pick(c.category,d);};box.appendChild(d);
  if(want&&c.category===want){hit=d;}
 });
 if(hit){pick(want,hit);}else{go(1);}
}
function pick(n,el){
 CUR=n;
 document.querySelectorAll('#cats .c').forEach(function(x){x.classList.remove('on');});
 el.classList.add('on');
 go(1);
}
async function go(p){
 if(p<1)p=1;
 if(PG>0&&p>PG)p=PG;
 const my=++REQ;
 const url='/api/shop/items?page='+p+'&page_size='+SIZE+'&icon_only='+(ONLY?1:0)
   +(CUR!=='全部'?'&category='+encodeURIComponent(CUR):'')
   +(Q?'&q='+encodeURIComponent(Q):'');
 document.getElementById('load').textContent='加载中…';
 const t0=performance.now();
 const r=await fetch(url);const j=await r.json();
 if(my!==REQ)return;
 P=j.page;PG=j.pages;
 const tb=document.getElementById('rows');tb.innerHTML='';
 const frag=document.createDocumentFragment();
 (j.items||[]).forEach(function(it){
  const tr=document.createElement('tr');
  tr.innerHTML='<td>'+it.id+'</td><td><img class="ico" loading="lazy" src="/shop_image/'+encodeURIComponent(it.category||'_未分类')+'/'+it.id+'.webp" data-none="/shop_image/'+encodeURIComponent(it.category||'_未分类')+'/'+it.id+'.png" alt="'+(it.icon==null?'':it.icon)+'" onerror="var d=this.dataset;if(!d.f&amp;&amp;d.none){d.f=1;this.src=d.none}else{this.onerror=null;this.src=&quot;/shop_image/_none.png&quot;}"></td><td>'+esc(it.name)+'</td>'
   +'<td class="d">'+esc(it.desc)+'</td><td class="tip">'+(it.quality==null?'':it.quality)+'</td><td class="p">'+it.price+'</td><td class="q">'+(it.qty||1)+' 个</td>'
    +'<td class="act">'+(it.once?'<span class="once">限1次</span>':'<input class="qty" type="number" min="1" max="50" step="1" value="1" data-price="'+it.price+'" data-qty="'+(it.qty||1)+'" title="份数">')+'<button class="buy" data-id="'+it.id+'" data-once="'+(it.once?1:0)+'" onclick="buy(this)">兑换</button></td>';
  frag.appendChild(tr);
 });
 tb.appendChild(frag);
 document.getElementById('sum').textContent='共 '+j.total+' 件';
 document.getElementById('pinfo').textContent='第 '+P+' / '+PG+' 页（每页 '+SIZE+'）';
 document.getElementById('bfirst').disabled=(P<=1);
 document.getElementById('bprev').disabled=(P<=1);
 document.getElementById('bnext').disabled=(P>=PG);
 document.getElementById('blast').disabled=(P>=PG);
 document.getElementById('load').textContent='加载完成 '+(performance.now()-t0).toFixed(0)+' ms';
}
document.getElementById('q').addEventListener('input',function(e){
 const v=e.target.value.trim();
 clearTimeout(window.__tm);
 window.__tm=setTimeout(function(){Q=v;go(1);},250);
});
document.getElementById('size').addEventListener('change',function(e){
 SIZE=parseInt(e.target.value,10)||60;go(1);
});
document.getElementById('onlyIcon').addEventListener('change',function(e){
 ONLY=e.target.checked?1:0;go(1);
});
function toast(t){var d=document.getElementById('toast');d.textContent=t;d.classList.add('on');clearTimeout(window.__tt);window.__tt=setTimeout(function(){d.classList.remove('on');},2800);}
function copyText(t){
 if(navigator.clipboard&&navigator.clipboard.writeText){return navigator.clipboard.writeText(t).catch(function(){return _legacyCopy(t);});}
 return _legacyCopy(t);
}
function _legacyCopy(t){
 return new Promise(function(res){var a=document.createElement('textarea');a.value=t;a.style.position='fixed';a.style.left='-9999px';document.body.appendChild(a);a.select();try{document.execCommand('copy');}catch(e){}a.remove();res();});
}
function buy(btn){
 var td=btn.parentNode,inp=td.querySelector('.qty');
 var id=btn.getAttribute('data-id');
 if(btn.getAttribute('data-once')==='1'){
  var cmd0='兑换 '+id;
  copyText(cmd0).then(function(){toast('已复制：'+cmd0+'（角色为唯一道具，同一角色只能兑换一次）—— 粘贴到「签到助手」发送');});
  return;
 }
 var n=Math.max(1,Math.min(50,parseInt(inp&&inp.value||'1',10)||1));
 if(inp)inp.value=n;
 var per=parseInt(inp&&inp.getAttribute('data-qty')||'1',10)||1;
 var price=parseInt(inp&&inp.getAttribute('data-price')||'0',10)||0;
 var cmd='兑换 '+id+(n>1?' '+n:'');
 var tot=per*n,cost=price*n;
 copyText(cmd).then(function(){toast('已复制：'+cmd+'（'+n+' 份，共 '+tot+' 个，花费 '+cost+'）—— 粘贴到「签到助手」发送');});
}
boot();
</script></body></html>"""


@app.get("/shop", response_class=HTMLResponse)
async def shop_page():
    return HTMLResponse(SHOP_PAGE)



# ---------------------------------------------------------------- 后台登录
_ADMIN_COOKIE = "ofps_admin"
_PUBLIC_PATHS = {"/login", "/logout", "/shop/list", "/api/shop", "/api/shop/items", "/favicon.ico"}
_PUBLIC_PREFIXES = ("/shop_image/",)


def _admin_password() -> str:
    return str(getattr(Config, "ADMIN_PASSWORD", "") or "").strip()


def _cookie_value() -> str:
    return hashlib.sha256(("ofps-admin::" + _admin_password()).encode("utf-8")).hexdigest()


def _admin_authed(request: Request) -> bool:
    """空密码 = 不校验；否则接受 cookie 会话，或 ADMIN_TOKEN 的 header/query。"""
    pw = _admin_password()
    if not pw:
        return True
    tok = str(getattr(Config, "ADMIN_TOKEN", "") or "").strip()
    if tok:
        got = request.headers.get("x-admin-token") or request.query_params.get("token") or ""
        if got and hmac.compare_digest(got, tok):
            return True
    c = request.cookies.get(_ADMIN_COOKIE) or ""
    return bool(c) and hmac.compare_digest(c, _cookie_value())


def _safe_next(nxt: str) -> str:
    nxt = (nxt or "").strip()
    if not nxt.startswith("/") or nxt.startswith("//") or nxt.startswith("/\\"):
        return "/"
    return nxt


LOGIN_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>开放空间 · 后台登录</title><style>
*{box-sizing:border-box}
body{background:#12141a;color:#e6e6e6;font:14px/1.6 system-ui;margin:0;height:100vh;display:flex;align-items:center;justify-content:center}
.card{width:340px;background:#1b1e26;border:1px solid #2a2f3a;border-radius:12px;padding:26px 24px}
h1{font-size:16px;margin:0 0 4px}
.tip{color:#6b7280;font-size:12px;margin-bottom:18px}
input{width:100%;background:#0f1116;color:#e6e6e6;border:1px solid #2a2f3a;border-radius:8px;padding:10px 12px;font-size:14px}
button{width:100%;margin-top:14px;background:#2f6fed;color:#fff;border:0;border-radius:8px;padding:10px;font-size:14px;cursor:pointer}
button:active{background:#255ecb}
.err{background:#3a1d1d;color:#ff9b9b;border:1px solid #5c2b2b;border-radius:8px;padding:8px 10px;font-size:12px;margin-bottom:14px}
</style></head><body>
<div class="card">
 <h1>开放空间 · 后台管理</h1>
 <div class="tip">请输入后台密码</div>
 __ERR__
 <form method="post" action="/login">
  <input type="password" name="password" placeholder="后台密码" autofocus autocomplete="current-password">
  <input type="hidden" name="next" value="__NEXT__">
  <button type="submit">进入后台</button>
 </form>
</div></body></html>"""


@app.get("/login", response_class=HTMLResponse)
async def admin_login_page(request: Request):
    nxt = _safe_next(request.query_params.get("next") or "/")
    return HTMLResponse(LOGIN_PAGE.replace("__NEXT__", html.escape(nxt)).replace("__ERR__", ""))


@app.post("/login")
async def admin_login_submit(request: Request):
    raw = (await request.body()).decode("utf-8", "replace")
    data = parse_qs(raw)
    pw = (data.get("password") or [""])[0]
    nxt = _safe_next((data.get("next") or ["/"])[0])
    if not _admin_password() or hmac.compare_digest(pw, _admin_password()):
        resp = RedirectResponse(nxt, status_code=302)
        resp.set_cookie(_ADMIN_COOKIE, _cookie_value(), max_age=7 * 24 * 3600,
                        httponly=True, samesite="lax", path="/")
        return resp
    page = LOGIN_PAGE.replace("__NEXT__", html.escape(nxt)).replace(
        "__ERR__", '<div class="err">密码不对，再试一次</div>')
    return HTMLResponse(page, status_code=401)


@app.get("/logout")
async def admin_logout():
    resp = RedirectResponse("/login", status_code=302)
    resp.delete_cookie(_ADMIN_COOKIE, path="/")
    return resp


@app.middleware("http")
async def _admin_guard(request: Request, call_next):
    """除商品列表与其接口/图片外，一律要登录。"""
    path = request.scope.get("path") or "/"
    if path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES):
        return await call_next(request)
    if _admin_authed(request):
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"ok": False, "error": "需要登录后台"}, status_code=401)
    return RedirectResponse("/login?next=" + quote(path), status_code=302)
