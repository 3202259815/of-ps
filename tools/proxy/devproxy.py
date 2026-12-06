# -*- coding: utf-8 -*-
"""of-ps 反代（P0）：把 inutan.com 的 HTTP/HTTPS 请求接进来。

- http://host:18881/*  -> 127.0.0.1:25565（of-ps 的 dispatch）
- https://host:443/*   -> 非 SDK 路径同样转发；/open/oauth 先给占位登录页
所有请求都写 logs/proxy.log，便于确认真实客户端打到了哪里。
"""
import argparse
import http.client
import os
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "logs")
LOG_PATH = os.path.join(LOG_DIR, "proxy.log")
_lock = threading.Lock()


def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    with _lock:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8", errors="replace") as f:
            f.write(line + "\n")
    print(line, flush=True)


def _authenticate(username, password):
    """P0：任何非空账号密码都映射到 10001。P2 会换成真实账号库。"""
    return 10001, "@126@local", ""


OAUTH_HTML = r"""<!doctype html><html><head><meta charset="utf-8">
<title>of-ps 登录</title><style>
body{font-family:system-ui,Segoe UI,sans-serif;background:#12161c;color:#e6e6e6;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.card{background:#1b212b;padding:26px 30px;border-radius:12px;width:330px}
h1{font-size:17px;margin:0 0 16px}input{width:100%;box-sizing:border-box;margin:5px 0 12px;
padding:9px;border-radius:8px;border:1px solid #333c4a;background:#0f1319;color:#eee}
button{width:100%;padding:10px;border:0;border-radius:8px;background:#2ea3f2;color:#fff;
font-size:15px;cursor:pointer}button:disabled{opacity:.6}small{color:#8b98a8;line-height:1.5}
#msg{color:#ff8b8b;font-size:12px;min-height:16px;margin-bottom:8px}
</style></head><body><div class="card">
<h1>开放空间 · 本地账号登录</h1>
<label>账号</label><input id="u" value="15676253198" autocomplete="username">
<label>密码</label><input id="p" type="password" value="223311qwe" autocomplete="current-password">
<div id="msg"></div>
<button id="btn" onclick="doLogin()">登 录</button>
<p><small>of-ps reverse proxy (P0)</small></p>
</div>
<script src="/qwebchannel.js"></script>
<script>
var bridgeReady = false;
function initBridge(){
  if (typeof QWebChannel === 'undefined') return;
  if (typeof qt === 'undefined' || !qt.webChannelTransport) return;
  new QWebChannel(qt.webChannelTransport, function(channel){
    window.bridge = channel.objects.bridge;
    bridgeReady = true;
    log('bridge ok');
    doAction('init', {});
  });
}
function log(s){ document.getElementById('msg').textContent = s; console.log(s); }
function doAction(action, data){
  var params = {action: action, data: data};
  try { window.bridge.callback(JSON.stringify(params)); log('sent ' + action); }
  catch(e){ log('bridge err: ' + e); }
}
function doLogin(){
  var u = document.getElementById('u').value;
  var p = document.getElementById('p').value;
  document.getElementById('btn').disabled = true;
  log('登录中...');
  fetch('/open/oauth/login', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({username:u, password:p})})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if (!j.ok) { log(j.error || '登录失败'); document.getElementById('btn').disabled=false; return; }
      log('登录成功 uid=' + j.uid);
      if (!bridgeReady) { initBridge(); }
      doAction('loginSuccess', {uid: String(j.uid), username: j.username, authToken: j.token});
    })
    .catch(function(e){ log('请求失败: ' + e); document.getElementById('btn').disabled=false; });
}
initBridge();
setTimeout(initBridge, 300);
</script></body></html>"""

OK_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>ok</title></head>
<body style="font-family:system-ui;background:#12161c;color:#8fe">
<p>loginSuccess (P0 placeholder)</p></body></html>"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ofps-proxy"
    target_port = 25565
    target_host = "127.0.0.1"
    host_label = ""

    # ---------- helpers ----------
    def _tag(self):
        return "[%s]" % self.host_label

    def _send_simple(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        log("%s %s %s -> %d(local)" % (self._tag(), self.command, self.path, code))

    def _read_body(self):
        n = self.headers.get("Content-Length")
        if n:
            try:
                return self.rfile.read(int(n))
            except Exception:
                return b""
        return b""

    def _proxy(self):
        path = self.path or "/"
        body = self._read_body()
        conn = http.client.HTTPConnection(self.target_host, self.target_port, timeout=30)

        headers = {}
        for k, v in self.headers.items():
            if k.lower() in ("host", "connection", "proxy-connection", "keep-alive",
                             "transfer-encoding", "upgrade"):
                continue
            headers[k] = v
        headers["Host"] = "%s:%d" % (self.target_host, self.target_port)
        headers["X-Forwarded-Host"] = self.headers.get("Host", "")
        headers["X-Forwarded-Proto"] = "https" if isinstance(self.connection, ssl.SSLSocket) else "http"
        if body:
            headers["Content-Length"] = str(len(body))

        code = 502
        data = b""
        ctype = "text/plain; charset=utf-8"
        try:
            conn.request(self.command, path, body=body, headers=headers)
            resp = conn.getresponse()
            code = resp.status
            data = resp.read()
            ctype = resp.getheader("Content-Type") or ctype
        except Exception as exc:  # noqa: BLE001
            data = ("proxy error: %s" % exc).encode("utf-8")
        finally:
            conn.close()

        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        log("%s %s %s -> %d (%d bytes) host=%s" % (
            self._tag(), self.command, path.split("?")[0], code, len(data),
            self.headers.get("Host", "")))

    # ---------- verbs ----------
    def do_GET(self):
        p = urlsplit(self.path).path
        if p == "/open/oauth":
            return self._send_simple(200, OAUTH_HTML)
        if p == "/qwebchannel.js":
            try:
                with open(os.path.join(HERE, "qwebchannel.js"), "rb") as f:
                    return self._send_simple(200, f.read(), "application/javascript; charset=utf-8")
            except Exception as exc:  # noqa: BLE001
                return self._send_simple(500, "qwebchannel.js missing: %s" % exc)
        if p.startswith("/loginSuccess"):
            return self._send_simple(200, OK_HTML)
        if p.startswith("/loginCancel"):
            return self._send_simple(200, OK_HTML)
        return self._proxy()

    def do_POST(self):
        p = urlsplit(self.path).path
        if p == "/open/oauth/login":
            raw = self._read_body()
            log("%s oauth login: %s" % (self._tag(), raw[:200]))
            uid, username, token, err = 0, "", "", ""
            try:
                import json
                req = json.loads(raw.decode("utf-8") or "{}")
                username = (req.get("username") or "").strip()
                password = req.get("password") or ""
                if not username or not password:
                    err = "账号或密码为空"
                else:
                    uid, token, err = _authenticate(username, password)
            except Exception as exc:  # noqa: BLE001
                err = "请求解析失败: %s" % exc
            if err:
                payload = {"ok": False, "error": err}
            else:
                payload = {"ok": True, "uid": uid, "username": username, "token": token}
            import json as _json
            return self._send_simple(200, _json.dumps(payload, ensure_ascii=False),
                                     "application/json; charset=utf-8")
        return self._proxy()

    do_PUT = do_POST
    do_DELETE = do_GET
    do_PATCH = do_POST

    def log_message(self, fmt, *args):  # 静音默认日志
        pass


class PlainServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class TLSServer(PlainServer):
    def __init__(self, addr, handler, ctx):
        super().__init__(addr, handler)
        self.ctx = ctx

    def get_request(self):
        sock, addr = self.socket.accept()
        return self.ctx.wrap_socket(sock, server_side=True), addr


def serve(port, use_tls, cert, key, target_port, label, target_host="127.0.0.1"):
    handler = type("H_%d" % port, (Handler,), {"target_port": target_port,
                                               "target_host": target_host, "host_label": label})
    if use_tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        try:
            ctx.set_alpn_protocols(["http/1.1"])
        except NotImplementedError:
            pass
        srv = TLSServer(("0.0.0.0", port), handler, ctx)
    else:
        srv = PlainServer(("0.0.0.0", port), handler)
    log("listen %s :%d -> %s:%d (tls=%s)" % (label, port, target_host, target_port, use_tls))
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--http-port", type=int, default=18881)
    ap.add_argument("--https-port", type=int, default=443)
    ap.add_argument("--target-host", default="127.0.0.1")
    ap.add_argument("--target-port", type=int, default=25565)
    ap.add_argument("--cert", default=os.path.join(HERE, "server.crt"))
    ap.add_argument("--key", default=os.path.join(HERE, "server.key"))
    ap.add_argument("--no-tls", action="store_true")
    args = ap.parse_args()

    threads = [threading.Thread(target=serve, args=(
        args.http_port, False, args.cert, args.key, args.target_port, "http", args.target_host), daemon=True)]
    if not args.no_tls:
        threads.append(threading.Thread(target=serve, args=(
            args.https_port, True, args.cert, args.key, args.target_port, "https", args.target_host), daemon=True))
    for t in threads:
        t.start()
    log("proxy ready")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
