"""一键启动：反代 + 登录器界面

设计约定：
- **服务端由管理员自己启动**（在 of-ps 目录里 `python main.py`），登录器不负责起服务端。
- 玩家这一侧只需要：双击 `启动登录器.bat` -> 起反代 -> 打开登录界面 -> 点登录进游戏。
- 如果管理员确实想让登录器顺带把服务端也拉起来，可以在 config.ini 里设
  `auto_start_server = 1`（仅本机 127.0.0.1 时生效）。
"""

import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER_DIR = r"D:\OpenSpace_Extract_unity\ofps"
PROXY_DIR = r"D:\OpenSpace_Extract\_tools\proxy"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

LOG_PATH = os.path.join(HERE, "startup.log")


def listening(port: int, host="127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def wait_port(port: int, timeout=40, host="127.0.0.1") -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if listening(port, host):
            return True
        time.sleep(0.5)
    return False


def logline(s: str):
    try:
        print(s)
    except Exception:
        pass  # pythonw 下没有 stdout
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {s}\n")
    except OSError:
        pass


def proxy_exe() -> str:
    cand = os.path.join(SERVER_DIR, "venv", "Scripts", "pythonw.exe")
    return cand if os.path.exists(cand) else sys.executable


def ensure_proxy(target_host="127.0.0.1", target_port=25565):
    if listening(18881) and listening(443):
        return "反代已在运行"
    script = os.path.join(PROXY_DIR, "devproxy.py")
    if not os.path.exists(script):
        return f"找不到反代脚本：{script}"
    subprocess.Popen(
        [proxy_exe(), script,
         "--target-host", str(target_host), "--target-port", str(target_port)],
        cwd=PROXY_DIR,
        creationflags=CREATE_NO_WINDOW,
    )
    ok = wait_port(18881) and wait_port(443)
    return "反代已启动" if ok else "反代启动失败（端口 18881/443 可能被占用）"


def maybe_start_server(cfg, host: str):
    """只有显式开启 auto_start_server 且是本机时，才帮忙拉起服务端。"""
    if str(cfg.get("auto_start_server", "0")).strip() not in ("1", "true", "True"):
        return None
    if host not in ("127.0.0.1", "localhost"):
        return "远程服务器：不启动本地服务端"
    if listening(25565) and listening(25566):
        return "服务端已在运行"
    py = os.path.join(SERVER_DIR, "venv", "Scripts", "python.exe")
    if not os.path.exists(py):
        return f"找不到服务端 Python：{py}"
    subprocess.Popen(
        ["cmd", "/c", "start", "", "/min", "cmd", "/k",
         f'cd /d "{SERVER_DIR}" && "{py}" main.py'],
        cwd=SERVER_DIR,
        shell=False,
    )
    ok = wait_port(25565) and wait_port(25566)
    return "服务端已启动" if ok else "服务端启动超时（看那个最小化的黑窗口报什么错）"


def main():
    logline("=== 启动登录器 ===")
    sys.path.insert(0, HERE)
    import launcher

    try:
        cfg = launcher.load_config()
        addr, _msg = launcher.parse_addr(cfg.get("server_addr", ""))
        host, port = addr if addr else ("127.0.0.1", "25565")

        extra = maybe_start_server(cfg, host)
        if extra:
            logline(extra)

        if not (listening(25565, host) if host not in ("127.0.0.1", "localhost")
                else (listening(25565) and listening(25566))):
            logline(f"提醒：{host}:{port} 连不上 —— 服务端还没启动？"
                    f"（在 of-ps 目录里跑 python main.py）")

        logline(ensure_proxy(host, int(port)))
    except Exception as e:
        logline(f"启动反代失败: {e}")

    cfg = launcher.load_config()
    ok, detail = launcher.check_server(cfg)
    logline(detail)
    launcher.run_gui()


if __name__ == "__main__":
    main()
