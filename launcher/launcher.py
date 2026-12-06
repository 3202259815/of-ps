"""开放空间 · 本地登录器

作用：账号密码 -> /account/login 拿 uid+token -> 启动原版 launcher.exe
      -> 找到命名管道 quickpc<PID> 写入 loginSuccess -> 关掉 PCSDKUI 窗口。

不修改客户端任何文件（依赖已装好的 hosts + 本地 CA，由 tools/proxy/setup_admin.ps1 完成）。

用法：
    python launcher.py                # 图形界面
    python launcher.py --headless --user test1 --pass 123456   # 命令行自测
"""

import argparse
import configparser
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request

FROZEN = bool(getattr(sys, "frozen", False))
# 打包成 exe 后：资源在 sys._MEIPASS，配置文件放在 exe 旁边
BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.dirname(os.path.abspath(__file__))
if FROZEN:
    HERE = os.path.dirname(os.path.abspath(sys.executable))
CONFIG_PATH = os.path.join(HERE, "config.ini")
PROXY_DIR = os.path.join(BASE, "proxy") if FROZEN else os.path.join(os.path.dirname(HERE), "tools", "proxy")

DEFAULTS = {
    "game_dir": r"D:\OpenSpace_Extract\LOLO版游戏客户端",
    "game_exe": r"D:\OpenSpace_Extract\LOLO版游戏客户端\launcher.exe",
    "server_addr": "127.0.0.1:25565",
    "server_host": "127.0.0.1",
    "server_port": "25565",
    "remember_user": "",
    "remember_pass": "",
    "remember_nick": "",
    "remember_birth": "",
    "auto_start_server": "0",
}


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
def _enc(s: str) -> str:
    import base64
    return base64.b64encode(s.encode("utf-8")).decode("ascii") if s else ""


def _dec(s: str) -> str:
    import base64
    try:
        return base64.b64decode(s.encode("ascii")).decode("utf-8") if s else ""
    except Exception:
        return ""


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        p = configparser.ConfigParser()
        p.read(CONFIG_PATH, encoding="utf-8")
        if p.has_section("launcher"):
            for k in DEFAULTS:
                if p.has_option("launcher", k):
                    cfg[k] = p.get("launcher", k)
    return cfg


def save_config(cfg: dict):
    p = configparser.ConfigParser()
    p["launcher"] = {k: str(v) for k, v in cfg.items()}
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        p.write(f)


# --------------------------------------------------------------------------- #
# 服务端
# --------------------------------------------------------------------------- #
def api(cfg, path, payload=None, timeout=30):
    url = f"http://{cfg['server_host']}:{cfg['server_port']}{path}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST" if data else "GET"
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def check_server(cfg) -> tuple:
    host, port = cfg["server_host"], int(cfg["server_port"])
    for p in (port, port + 1):
        try:
            with socket.create_connection((host, p), timeout=2):
                pass
        except OSError as e:
            return False, f"服务端未启动：{host}:{p} 连不上（{e.__class__.__name__}）"
    try:
        api(cfg, "/account/profile?uid=10001", None, timeout=5)
    except Exception:
        pass  # 这个接口 404 也无所谓，端口通了就行
    return True, "服务端正常"


# --------------------------------------------------------------------------- #
# 游戏 + 管道
# --------------------------------------------------------------------------- #
def list_quickpc_pipes() -> list:
    try:
        names = os.listdir(r"\\.\pipe\\")
    except OSError:
        return []
    return [n for n in names if n.lower().startswith("quickpc")]


def wait_pipe(timeout=90, want_pid=None) -> str:
    """等游戏创建 quickpc 管道；优先带 pid 的那个。"""
    deadline = time.time() + timeout
    last = []
    while time.time() < deadline:
        pipes = list_quickpc_pipes()
        last = pipes
        if want_pid is not None:
            for n in pipes:
                if n.lower() == f"quickpc{want_pid}".lower():
                    return n
        for n in pipes:
            if n.lower().startswith("quickpc") and n[7:].isdigit():
                return n
        time.sleep(0.25)
    raise TimeoutError(f"等不到 quickpc 管道，最后一次看到: {last}")


def send_login(pipe_name: str, uid, username: str, token: str):
    payload = {
        "action": "loginSuccess",
        "params": {
            "authToken": token,
            "timeleft": "-1",
            "uid": str(uid),
            "userToken": token,
            "username": username,
        },
    }
    line = json.dumps(payload, ensure_ascii=False) + "\r\n"
    path = "\\\\.\\pipe\\" + pipe_name
    with open(path, "wb", buffering=0) as f:
        f.write(line.encode("utf-8"))


# --------------------------------------------------------------------------- #
# 屏蔽自带的 QuickSDK 登录窗（PCSDKUI.exe）
# --------------------------------------------------------------------------- #
def _pids_by_name(exe_name: str):
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260),
        ]

    k32 = ctypes.windll.kernel32
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    pe = PROCESSENTRY32()
    pe.dwSize = ctypes.sizeof(pe)
    out = []
    if k32.Process32First(snap, ctypes.byref(pe)):
        while True:
            if pe.szExeFile.decode("mbcs", "ignore").lower() == exe_name.lower():
                out.append(int(pe.th32ProcessID))
            if not k32.Process32Next(snap, ctypes.byref(pe)):
                break
    k32.CloseHandle(snap)
    return out


def _hide_pid_windows(pid: int) -> int:
    """把某个进程的所有顶层窗口隐藏（不杀进程，避免 SDK 侧报错）。"""
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.windll.user32
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    hidden = [0]

    def cb(hwnd, _lparam):
        p = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and u32.IsWindowVisible(hwnd):
            u32.ShowWindow(hwnd, 0)  # SW_HIDE
            hidden[0] += 1
        return True

    u32.EnumWindows(WNDENUMPROC(cb), 0)
    return hidden[0]


def watch_sdk_window(stop_event, log=print, seconds=120):
    """后台盯着 PCSDKUI，一冒头就藏起来。"""
    end = time.time() + seconds
    seen = 0
    while time.time() < end and not stop_event.is_set():
        for pid in _pids_by_name("PCSDKUI.exe"):
            n = _hide_pid_windows(pid)
            if n and seen < 3:
                seen += 1
                log("已隐藏自带登录窗口 PCSDKUI")
        time.sleep(0.08)


def kill_pcsdkui():
    subprocess.run(
        ["taskkill", "/F", "/IM", "PCSDKUI.exe"],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def parse_addr(s: str):
    """把 127.0.0.1 / 127.0.0.1:25565 / http://1.2.3.4:25565 统一成 (host, port)。"""
    s = (s or "").strip()
    if not s:
        return None, "服务器地址不能为空"
    for pre in ("http://", "https://"):
        if s.lower().startswith(pre):
            s = s[len(pre):]
    s = s.rstrip("/")
    host, port = s, "25565"
    if ":" in s:
        host, port = s.rsplit(":", 1)
    if not host or " " in host:
        return None, "服务器地址格式不对：%s" % s
    if not port.isdigit() or not (1 <= int(port) <= 65535):
        return None, "端口不对：%s" % port
    return (host, port), "%s:%s" % (host, port)


def validate_game_exe(exe_path: str):
    """确认选的是《开放空间》的 launcher.exe。返回 (ok, 说明)。"""
    if not exe_path:
        return False, "还没有选择游戏启动器"
    exe_path = os.path.abspath(exe_path)
    if not os.path.isfile(exe_path):
        return False, f"文件不存在：{exe_path}"
    if os.path.basename(exe_path).lower() != "launcher.exe":
        return False, "请选择游戏目录里的 launcher.exe"
    game_dir = os.path.dirname(exe_path)
    must = [
        os.path.join(game_dir, "launcher_Data"),
        os.path.join(game_dir, "GameAssembly.dll"),
        os.path.join(game_dir, "UnityPlayer.dll"),
        os.path.join(game_dir, "launcher_Data", "data.unity3d"),
    ]
    missing = [os.path.basename(p) for p in must if not os.path.exists(p)]
    if missing:
        return False, "这不像是《开放空间》：缺少 " + "、".join(missing)
    return True, game_dir


def start_game(cfg, log):
    exe = cfg.get("game_exe") or os.path.join(cfg.get("game_dir", ""), "launcher.exe")
    ok, info = validate_game_exe(exe)
    if not ok:
        raise RuntimeError(info)
    game_dir = info
    exe = os.path.abspath(exe)
    log(f"启动游戏：{exe}")
    p = subprocess.Popen([exe], cwd=game_dir)
    return p


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
PROXY_DIR = PROXY_DIR  # 见文件顶部（打包后指向 _MEIPASS/proxy）


def _port_open(host, port, timeout=0.4) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout):
            return True
    except OSError:
        return False


def _proxy_exe() -> str:
    cand = r"D:\OpenSpace_Extract_unity\ofps\venv\Scripts\pythonw.exe"
    return cand if os.path.exists(cand) else sys.executable


def ensure_proxy(cfg, log=print, wait=15) -> tuple:
    """确保本地反代在 18881(HTTP) / 443(HTTPS) 监听，没起就拉起来。

    客户端用 hosts 把 *.inutan.com 指向 127.0.0.1，反代一旦没人听，
    客户端会掉到官方备用服，玩家看到的就是「SDK登录校验失败」。
    """
    host = cfg.get("server_host") or "127.0.0.1"
    try:
        port = int(cfg.get("server_port") or 25565)
    except (TypeError, ValueError):
        port = 25565
    if _port_open("127.0.0.1", 18881):
        return True, "反代已在运行"
    if FROZEN:
        # 单文件模式：用同一个 exe 的 --proxy-only 分支，不需要外部 python
        cmd = [sys.executable, "--proxy-only",
               "--target-host", host, "--target-port", str(port)]
        cwd = HERE
    else:
        script = os.path.join(PROXY_DIR, "devproxy.py")
        if not os.path.exists(script):
            return False, "找不到反代脚本：%s" % script
        cmd = [_proxy_exe(), script, "--target-host", host, "--target-port", str(port)]
        cwd = PROXY_DIR
    flags = 0
    for nm in ("DETACHED_PROCESS", "CREATE_NO_WINDOW", "CREATE_NEW_PROCESS_GROUP"):
        flags |= getattr(subprocess, nm, 0)
    log("反代没在运行，正在启动…（目标 %s:%d）" % (host, port))
    try:
        subprocess.Popen(cmd, cwd=cwd, creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)
    except Exception as exc:  # noqa: BLE001
        return False, "启动反代失败：%s" % exc
    for _ in range(int(wait * 5)):
        if _port_open("127.0.0.1", 18881):
            return True, "反代已启动（18881 -> %s:%d）" % (host, port)
        time.sleep(0.2)
    return False, "反代启动超时：18881 没有监听（检查 443/18881 是否被占用）"


HOSTS_PATH = r"C:\Windows\System32\drivers\etc\hosts"
HOSTS_MARK = "# >>> of-ps reverse proxy >>>"
HOSTS_HOSTS = ("dsp-prod-of.inutan.com", "sdkapi-of.inutan.com", "sdkapi-sz.inutan.com")
CA_NAME = "of-ps Local CA"


def is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _hosts_ok() -> bool:
    try:
        with open(HOSTS_PATH, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except Exception:  # noqa: BLE001
        return False
    return all(h in text for h in HOSTS_HOSTS)


def _cert_ok() -> bool:
    try:
        out = subprocess.run(["certutil", "-store", "Root"], capture_output=True,
                             text=True, errors="ignore", timeout=20).stdout
        return CA_NAME in out
    except Exception:  # noqa: BLE001
        return False


def setup_needed() -> bool:
    return not (_hosts_ok() and _cert_ok())


def run_setup(log=print) -> bool:
    """装 CA 到「受信任的根证书颁发机构」+ 写 hosts（需要管理员）。"""
    ca = os.path.join(PROXY_DIR, "ca.crt")
    if not os.path.exists(ca):
        log("找不到证书：%s" % ca)
        return False
    try:
        r = subprocess.run(["certutil", "-addstore", "-f", "Root", ca],
                           capture_output=True, text=True, errors="ignore", timeout=30)
        log("安装证书：%s" % ("成功" if r.returncode == 0 else "失败 " + (r.stdout or r.stderr)[:120]))
    except Exception as exc:  # noqa: BLE001
        log("安装证书异常：%s" % exc)
        return False
    try:
        with open(HOSTS_PATH, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
        if HOSTS_MARK in text:
            head = text.split(HOSTS_MARK)[0].rstrip()
        else:
            head = text.rstrip()
        block = [HOSTS_MARK] + ["127.0.0.1\t" + h for h in HOSTS_HOSTS] + ["# <<< of-ps reverse proxy <<<"]
        with open(HOSTS_PATH, "w", encoding="ascii", errors="ignore", newline="\n") as f:
            f.write(head + "\n" + "\n".join(block) + "\n")
        log("hosts 已写入")
    except Exception as exc:  # noqa: BLE001
        log("写 hosts 失败：%s" % exc)
        return False
    return _hosts_ok() and _cert_ok()


def ensure_setup(log=print, wait=90) -> tuple:
    """首次运行：确保 CA + hosts 就位；没权限就弹 UAC 让玩家点「是」。"""
    if not setup_needed():
        return True, "反代环境已就绪"
    if is_admin():
        ok = run_setup(log)
        return (ok, "环境安装完成" if ok else "环境安装失败（看日志）")
    log("首次运行：需要安装证书与 hosts，正在请求管理员权限…")
    try:
        import ctypes

        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, "--setup", HERE, 1)
        if int(rc) <= 32:
            return False, "没有拿到管理员权限（错误码 %s）" % rc
    except Exception as exc:  # noqa: BLE001
        return False, "请求管理员权限失败：%s" % exc
    for _ in range(int(wait * 2)):
        time.sleep(0.5)
        if not setup_needed():
            return True, "反代环境已配置完成"
    return False, "环境配置超时（请手动运行一次「以管理员身份运行」）"


def do_login_and_launch(cfg, username, password, log=print, register=False,
                        nickname=None, birthday=None) -> dict:
    ok, msg = check_server(cfg)
    log(msg)
    if not ok:
        return {"ok": False, "error": msg}

    ok, msg = ensure_setup(log)
    log(msg)
    if not ok:
        return {"ok": False, "error": msg}

    # 反代必须在跑：客户端用 hosts 把 *.inutan.com 指向 127.0.0.1，
    # 一旦 18881 没人听，客户端会掉到官方备用服，表现为「SDK登录校验失败」。
    pok, pmsg = ensure_proxy(cfg, log)
    log(pmsg)
    if not pok:
        return {"ok": False, "error": pmsg}

    payload = {"username": username, "password": password,
               "nickname": (nickname or "").strip() or username,
               "birthday": (birthday or "").strip()}

    def _try_login():
        return api(cfg, "/account/login", {"username": username, "password": password})

    if register:
        r = api(cfg, "/account/register", payload)
    else:
        r = _try_login()
        if not r.get("ok"):
            err = str(r.get("error") or "")
            # 没这个账号就自动注册，注册完直接登录（玩家只点一次登录）
            if ("不存在" in err) or ("not found" in err.lower()) or ("NOT_FOUND" in err):
                log(f"账号 {username} 不存在，自动注册…")
                reg = api(cfg, "/account/register", payload)
                if not reg.get("ok"):
                    msg2 = str(reg.get("error") or "注册失败")
                    log(f"自动注册失败：{msg2}")
                    return {"ok": False, "error": msg2}
                log("注册成功，正在登录…")
                r = _try_login()
    if not r.get("ok"):
        msg3 = str(r.get("error") or "登录失败")
        log(f"登录失败：{msg3}")
        return {"ok": False, "error": msg3}
    log(f"登录成功 uid={r['uid']} 昵称={r.get('nickname')}")
    uid, token = r["uid"], r["userToken"]

    # 昵称/生日：填了而且和当前不同就顺手更新（改昵称也走这里）
    want_nick = (nickname or "").strip()
    want_birth = (birthday or "").strip()
    if (want_nick and want_nick != (r.get("nickname") or "")) or (
        want_birth and want_birth != (r.get("birthday") or "")
    ):
        up = api(cfg, "/account/update", {
            "uid": uid, "token": token,
            "nickname": want_nick or None,
            "birthday": want_birth or None,
        })
        if up.get("ok"):
            log(f"资料已更新：昵称={up.get('nickname')} 生日={up.get('birthday')}")
            r["nickname"] = up.get("nickname")
        else:
            log(f"资料未更新：{up.get('error')}")

    # 先挂上「藏窗口」的看门狗，游戏一起来就把自带的 SDK 登录窗藏掉
    sdk_stop = threading.Event()
    threading.Thread(
        target=watch_sdk_window, args=(sdk_stop, log), daemon=True
    ).start()

    proc = start_game(cfg, log)
    log(f"游戏进程 PID={proc.pid}，等待管道…")
    pipe = wait_pipe(want_pid=proc.pid)
    log(f"找到管道：{pipe}")
    time.sleep(0.5)
    send_login(pipe, uid, username, token)
    log("已写入 loginSuccess")
    time.sleep(1.5)
    kill_pcsdkui()
    sdk_stop.set()
    log("已关闭 PCSDKUI（不影响已完成的登录）")
    return {"ok": True, "uid": uid, "pid": proc.pid, "pipe": pipe}


# --------------------------------------------------------------------------- #
# GUI
# --------------------------------------------------------------------------- #
def run_gui():
    import tkinter as tk
    from tkinter import messagebox, ttk

    cfg = load_config()
    root = tk.Tk()
    root.title("开放空间 · 登录器")
    root.geometry("470x452")
    root.resizable(False, False)

    log = tk.StringVar(value="准备就绪")

    # Tk 不是线程安全的：工作线程只往队列里丢文字，主线程定时取出来显示
    import queue
    _q = queue.Queue()

    def l(text):
        _q.put(str(text))

    def _pump():
        try:
            while True:
                log.set(_q.get_nowait())
                log_file_write(log.get())
        except queue.Empty:
            pass
        root.after(150, _pump)

    def log_file_write(s):
        try:
            with open(os.path.join(HERE, "launcher.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {s}\n")
        except OSError:
            pass

    root.after(150, _pump)

    ttk.Label(root, text="服务器").place(x=30, y=30)
    e_addr = ttk.Entry(root, width=27)
    e_addr.place(x=90, y=28)
    e_addr.insert(0, cfg.get("server_addr", "") or (cfg.get("server_host","127.0.0.1") + ":" + cfg.get("server_port","25565")))

    ttk.Label(root, text="账号").place(x=30, y=70)
    e_user = ttk.Entry(root, width=32)
    e_user.place(x=90, y=68)
    e_user.insert(0, cfg.get("remember_user", ""))

    ttk.Label(root, text="密码").place(x=30, y=110)
    e_pass = ttk.Entry(root, width=32, show="*")
    e_pass.place(x=90, y=108)
    e_pass.insert(0, _dec(cfg.get("remember_pass", "")))

    ttk.Label(root, text="昵称").place(x=30, y=150)
    e_nick = ttk.Entry(root, width=32)
    e_nick.place(x=90, y=148)
    e_nick.insert(0, cfg.get("remember_nick", ""))

    ttk.Label(root, text="生日").place(x=30, y=190)
    e_birth = ttk.Entry(root, width=32)
    e_birth.place(x=90, y=188)
    e_birth.insert(0, cfg.get("remember_birth", "") or "1992-01-02")

    ttk.Label(root, text="游戏路径").place(x=30, y=230)
    e_game = ttk.Entry(root, width=27)
    e_game.place(x=90, y=228)
    e_game.insert(0, cfg.get("game_exe", "") or cfg.get("game_dir", ""))

    def on_browse():
        from tkinter import filedialog
        sel = filedialog.askopenfilename(
            title="选择《开放空间》目录里的 launcher.exe",
            filetypes=[("launcher.exe", "launcher.exe"), ("程序", "*.exe")],
        )
        if not sel:
            return
        ok2, info2 = validate_game_exe(sel)
        if not ok2:
            messagebox.showerror("登录器", info2)
            return
        e_game.delete(0, "end")
        e_game.insert(0, sel)
        cfg["game_exe"] = sel
        cfg["game_dir"] = info2
        save_config(cfg)
        l(f"已选择游戏：{info2}")

    ttk.Button(root, text="选择游戏…", command=on_browse).place(x=90, y=262, width=120, height=26)

    ttk.Label(root, textvariable=log, foreground="#0a7").place(x=30, y=378)

    def worker(fn):
        def run():
            try:
                l("处理中…")
                res = fn()
                if isinstance(res, dict) and not res.get("ok"):
                    l(f"失败：{res.get('error') or '未知错误'}")
            except Exception as e:
                l(f"失败：{e}")
        threading.Thread(target=run, daemon=True).start()

    def on_login():
        u, p = e_user.get().strip(), e_pass.get()
        if not u or not p:
            messagebox.showwarning("登录器", "请输入账号和密码")
            return
        addr, addr_msg = parse_addr(e_addr.get())
        if addr is None:
            messagebox.showwarning("登录器", addr_msg)
            return
        cfg["server_addr"] = addr_msg
        cfg["server_host"] = addr[0]
        cfg["server_port"] = addr[1]
        gp = e_game.get().strip()
        ok_g, info_g = validate_game_exe(gp)
        if not ok_g:
            messagebox.showwarning("登录器", info_g + "\n\n请点「选择游戏…」指定 launcher.exe")
            return
        cfg["game_exe"] = gp
        cfg["game_dir"] = info_g
        nick, birth = e_nick.get().strip(), e_birth.get().strip()
        # 记住账号信息，下次打开自动填好
        cfg["remember_user"] = u
        cfg["remember_pass"] = _enc(p)
        cfg["remember_nick"] = nick
        cfg["remember_birth"] = birth
        save_config(cfg)
        worker(lambda: do_login_and_launch(cfg, u, p, l, nickname=nick, birthday=birth))

    ttk.Button(root, text="登录并启动游戏", command=on_login).place(x=30, y=304, width=410, height=42)
    root.mainloop()


def run_proxy_only(argv):
    """--proxy-only：在同一个 exe 里跑反代（给打包版用）。"""
    import traceback

    try:
        if PROXY_DIR not in sys.path:
            sys.path.insert(0, PROXY_DIR)
        import devproxy

        sys.argv = ["devproxy"] + list(argv)
        devproxy.main()
    except Exception:  # noqa: BLE001
        try:
            with open(os.path.join(HERE, "proxy_err.log"), "w", encoding="utf-8") as f:
                f.write("PROXY_DIR=%s\nFROZEN=%s\n\n" % (PROXY_DIR, FROZEN))
                f.write(traceback.format_exc())
        except Exception:
            pass
        raise


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--proxy-only", action="store_true")
    ap.add_argument("--setup", action="store_true")
    ap.add_argument("--user")
    ap.add_argument("--pass", dest="password")
    ap.add_argument("--register", action="store_true")
    ap.add_argument("--nickname", default=None)
    ap.add_argument("--birthday", default=None)
    ap.add_argument("--target-host", default="127.0.0.1")
    ap.add_argument("--target-port", type=int, default=25565)
    a, rest = ap.parse_known_args()
    if a.setup:
        sys.exit(0 if run_setup(print) else 1)
    if a.proxy_only:
        run_proxy_only(["--target-host", a.target_host, "--target-port", str(a.target_port)])
        return
    if a.headless:
        cfg = load_config()
        r = do_login_and_launch(cfg, a.user, a.password, print, register=a.register,
                                nickname=a.nickname, birthday=a.birthday)
        print(json.dumps(r, ensure_ascii=False))
        sys.exit(0 if r.get("ok") else 2)
    run_gui()


if __name__ == "__main__":
    main()
