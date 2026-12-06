import atexit
import logging
import signal
import threading
import os
import sys

import http_server.server as http_server
import http_server.admin_web as admin_web
from network.game_server import GameServer
import network.remote_link as remote_link
import utils.res_loader as res_loader
import utils.cmd as cmd
import utils.db as db
from utils import bot_checkin

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    # filename='a.log',
    # filemode='w' # a
)

logger = logging.getLogger(__name__)


_stop_once = threading.Event()


def _graceful_exit(signum, frame):
    # SIGTERM/SIGINT: 落盘一次后退出。
    if _stop_once.is_set():
        return
    _stop_once.set()
    try:
        db.exit()
    except Exception:
        logging.getLogger(__name__).exception("graceful save failed")
    logging.shutdown()
    os._exit(0)


def main():
    logger.info("OverFieldPS Start")

    # GIL
    if hasattr(sys, "_is_gil_enabled"):
        logger.info(f"GIL enabled: {sys._is_gil_enabled()}")
    else:
        logger.info(f"GIL enabled: True")

    atexit.register(db.exit)
    signal.signal(signal.SIGTERM, _graceful_exit)
    signal.signal(signal.SIGINT, _graceful_exit)
    # tmux 关闭会话/终端断开会发 SIGHUP, 同样必须落盘
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _graceful_exit)

    res_loader.init()
    db.init()
    try:
        bot_checkin.init_all()
    except Exception:
        logging.getLogger(__name__).exception("bot_checkin init failed")
    stop_event = cmd.start()

    # 定时落盘：主库的 execute 不自动 commit，强杀会丢档
    _autosave_stop = threading.Event()

    def _autosave_loop(evt, interval=3.0):
        while not evt.is_set():
            if evt.wait(interval):
                return
            try:
                inst = db.db
                if inst is not None and inst._conn is not None and inst._conn.total_changes != db._LAST_TOTAL:
                    db.save()
            except Exception:
                logging.getLogger(__name__).exception("autosave failed")

    threading.Thread(target=_autosave_loop, args=(_autosave_stop,), daemon=True, name="db-autosave").start()

    http_thread = threading.Thread(target=http_server.start, daemon=True)
    http_thread.start()

    admin_web.start_in_thread()

    game_server = GameServer()
    game_server_thread = threading.Thread(target=game_server.start, daemon=True)
    game_server_thread.start()

    remote_link.init()

    try:
        while not stop_event.is_set():
            stop_event.wait(0.1)
    except KeyboardInterrupt:
        stop_event.set()

    game_server.stop()

    try:
        _autosave_stop.set()
    except Exception:
        pass
    db.save()  # 退出前落盘(IN_MEMORY 模式回写磁盘快照)
    logger.info("Exited cleanly")


if __name__ == "__main__":
    main()
