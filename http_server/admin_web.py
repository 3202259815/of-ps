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
async def api_items(request: Request, q: str = "", limit: int = 60):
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
    return {"ok": True, "total": len(items), "items": hits[:max(1, min(limit, 200))]}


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


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>开放空间 · 后台管理</title>
<style>
* { box-sizing: border-box; }
body { margin:0; font:14px/1.6 "Microsoft YaHei",system-ui,sans-serif; background:#0f1218; color:#e6e8ee; }
header { padding:14px 20px; background:#161b24; border-bottom:1px solid #232a36; display:flex; gap:14px; align-items:center; }
header h1 { font-size:16px; margin:0; font-weight:600; }
.badge { font-size:12px; padding:2px 8px; border-radius:10px; background:#1f2733; color:#8fb8ff; }
main { display:grid; grid-template-columns: 320px 1fr; gap:0; height:calc(100vh - 52px); }
aside { border-right:1px solid #232a36; overflow:auto; padding:10px; }
section { padding:16px 20px; overflow:auto; }
input,button,select { font:inherit; background:#1b2130; color:#e6e8ee; border:1px solid #2b3444; border-radius:6px; padding:6px 9px; }
button { cursor:pointer; }
button.primary { background:#2f6fed; border-color:#2f6fed; }
button.warn { background:#8b3a3a; border-color:#8b3a3a; }
button:hover { filter:brightness(1.1); }
.p { padding:7px 9px; border-radius:6px; cursor:pointer; display:flex; justify-content:space-between; gap:8px; }
.p:hover { background:#1b2130; }
.p.active { background:#233150; }
.p .u { color:#8a93a6; font-size:12px; }
.dot { width:7px; height:7px; border-radius:50%; display:inline-block; margin-right:6px; background:#4a5262; }
.dot.on { background:#38c172; box-shadow:0 0 6px #38c172; }
.row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-bottom:12px; }
.card { background:#161b24; border:1px solid #232a36; border-radius:8px; padding:14px; margin-bottom:14px; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th,td { text-align:left; padding:5px 6px; border-bottom:1px solid #202734; }
th { color:#8a93a6; font-weight:500; }
.tip { color:#8a93a6; font-size:12px; }
#msg { min-height:22px; color:#8fb8ff; }
#items tbody tr { cursor:pointer; }
#items tbody tr:hover { background:#1b2130; }
</style></head><body>
<header>
  <h1>开放空间 · 后台管理</h1>
  <span class="badge" id="stat">加载中…</span>
  <span class="tip">选中玩家后发放物品（复用服务端 give 指令，玩家需在线）</span>
</header>
<main>
  <aside>
    <div class="row"><input id="q" placeholder="搜索玩家名 / UID" style="flex:1"><button onclick="loadPlayers()">刷新</button></div>
    <div id="plist"></div>
  </aside>
  <section>
    <div class="card">
      <div class="row"><b id="who">未选择玩家</b></div>
      <div class="row">
        <button class="primary" onclick="giveAll()">发放全部物品</button>
        <span class="tip">等价于 GM：give &lt;uid&gt; all</span>
      </div>
    </div>
    <div class="card">
      <div class="row">
        <input id="iq" placeholder="物品 ID 或名称，如 713285 / 舞蹈" style="flex:1">
        <button onclick="searchItems()">搜索物品</button>
      </div>
      <div class="row" style="gap:6px">
        <input id="iid" placeholder="物品 ID" style="width:140px">
        <input id="inum" placeholder="数量" value="1" style="width:90px">
        <button class="primary" onclick="giveOne()">发放</button>
        <span class="tip">按 ID 直接发放</span>
      </div>
      <div style="max-height:46vh; overflow:auto">
        <table id="items"><thead><tr><th>ID</th><th>名称</th><th>tag</th><th>品质</th></tr></thead><tbody></tbody></table>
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
function pick(uid) {
  cur = players.find(p => p.uid === uid);
  document.getElementById('who').textContent = cur ? `已选择：${cur.name || '(无名)'} · UID ${cur.uid} · ${cur.online?'在线':'离线'}` : '未选择玩家';
  document.querySelectorAll('.p').forEach(el => el.classList.toggle('active', Number(el.dataset.uid) === uid));
}
async function searchItems() {
  const d = await j('/api/items?q=' + encodeURIComponent(document.getElementById('iq').value || ''));
  const tb = document.querySelector('#items tbody');
  if (!d.ok) { msg(d.error || '搜索失败'); return; }
  tb.innerHTML = d.items.map(it => `<tr onclick="fillItem(${it.id})">
      <td>${it.id}</td><td>${it.name || ''}</td><td>${it.tag ?? ''}</td><td>${it.quality ?? ''}</td></tr>`).join('')
    || '<tr><td colspan="4" class="tip">没有匹配物品</td></tr>';
  msg(`共 ${d.total} 个物品，显示 ${d.items.length} 个`);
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
</script></body></html>
"""


def start(port: int = None):
    port = int(port or getattr(Config, "ADMIN_PORT", 8081) or 8081)
    logger.info("admin web on http://0.0.0.0:%s", port)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning", log_config=None)


def start_in_thread(port: int = None):
    threading.Thread(target=start, args=(port,), daemon=True, name="admin-web").start()
