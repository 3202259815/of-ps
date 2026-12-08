"""后台管理网页：玩家列表 / 发放物品 / 发放全部物品。

复用 utils.cmd_exec.give 的实现（与游戏内 GM 指令同一套逻辑），
额外提供资源表的物品搜索，方便在网页上挑物品。
"""
import json
import logging
import os
import threading

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

import utils.cmd_exec as ce
from config import Config

logger = logging.getLogger("admin")

app = FastAPI(title="of-ps admin", docs_url=None, redoc_url=None)

_ITEMS = None          # [{id, tag, quality, name, desc}]
_ITEMS_LOCK = threading.Lock()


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
async def api_items(request: Request, q: str = "", page: int = 1, page_size: int = 60):
    if not _token_ok(request):
        return JSONResponse({"ok": False, "error": "token 无效"}, status_code=403)
    items = _load_items()
    q = (q or "").strip()
    if q:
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
    return {
        "ok": True, "total": total, "page": page, "pages": pages, "page_size": size,
        "items": hits[start:start + size],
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
</style></head><body>
<header>
  <h1>开放空间 · 后台管理</h1>
  <nav>
    <button id="tab-items" class="on" onclick="showPage('items')">发放物品</button>
    <button id="tab-mail" onclick="showPage('mail')">邮箱系统</button>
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
        <h3>物品搜索</h3>
        <div class="row">
          <input id="iq" placeholder="物品 ID 或名称，如 713285 / 舞蹈" style="flex:1">
          <button onclick="searchItems()">搜索</button>
        </div>
        <div style="max-height:52vh; overflow:auto">
          <table id="items"><thead><tr><th>ID</th><th>名称</th><th>tag</th><th>品质</th></tr></thead><tbody></tbody></table>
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
        <div class="row" style="margin-top:8px">
          <textarea id="wmItems" rows="3" placeholder="附件：每行一个「物品ID 数量」" style="width:100%"></textarea>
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
          <textarea id="mtItems" rows="2" placeholder="附件：每行「物品ID 数量」" style="width:100%"></textarea>
          <label class="tip" style="display:block;margin-top:6px"><input type="checkbox" id="skipChk"> 跳过物品校验（仅测试用，会发出配置表里不存在的 ID）</label>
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
let iqPage = 1;
function pick(uid) {
  cur = players.find(p => p.uid === uid);
  document.getElementById('who').textContent = cur ? `已选择：${cur.name || '(无名)'} · UID ${cur.uid} · ${cur.online?'在线':'离线'}` : '未选择玩家';
  document.querySelectorAll('.p').forEach(el => el.classList.toggle('active', Number(el.dataset.uid) === uid));
  if (document.getElementById('page-mail').classList.contains('on')) { loadMailList(); }
}
async function searchItems(page) {
  if (page) { iqPage = page; } else { iqPage = 1; }
  const d = await j('/api/items?q=' + encodeURIComponent(document.getElementById('iq').value || '')
    + '&page=' + iqPage + '&page_size=60');
  const tb = document.querySelector('#items tbody');
  if (!d.ok) { msg(d.error || '搜索失败'); return; }
  tb.innerHTML = d.items.map(it => `<tr onclick="fillItem(${it.id})">
      <td>${it.id}</td><td>${it.name || ''}</td><td>${it.tag ?? ''}</td><td>${it.quality ?? ''}</td></tr>`).join('')
    || '<tr><td colspan="4" class="tip">没有匹配物品</td></tr>';
  let pg = document.getElementById('ipager');
  if (!pg) {
    pg = document.createElement('div');
    pg.id = 'ipager';
    pg.style.cssText = 'margin:6px 0;display:flex;gap:8px;align-items:center';
    document.querySelector('#items').after(pg);
  }
  pg.innerHTML = '<button ' + (d.page <= 1 ? 'disabled' : '') + ' onclick="searchItems(' + (d.page - 1) + ')">上一页</button>'
    + '<span>' + d.page + ' / ' + d.pages + ' 页（共 ' + d.total + ' 个）</span>'
    + '<button ' + (d.page >= d.pages ? 'disabled' : '') + ' onclick="searchItems(' + (d.page + 1) + ')">下一页</button>';
  msg('共 ' + d.total + ' 个物品，第 ' + d.page + '/' + d.pages + ' 页，本页 ' + d.items.length + ' 个');
}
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
loadPlayers(); searchItems();
async function loadSettings() {
  const d = await j('/api/settings');
  if (!d.ok) return;
  document.getElementById('allowReg').checked = !!d.allow_register;
  const w = d.welcome_mail || {};
  document.getElementById('wmSender').value = w.sender || 'aac';
  document.getElementById('wmTitle').value = w.title || '';
  document.getElementById('wmContent').value = w.content || '';
  document.getElementById('wmItems').value = w.items_text || '';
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
    logger.info("admin web on http://0.0.0.0:%s", port)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning", log_config=None)


def start_in_thread(port: int = None):
    threading.Thread(target=start, args=(port,), daemon=True, name="admin-web").start()
