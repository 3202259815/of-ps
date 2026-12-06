"""运行期可改的开关（后台管理页写、服务端各模块读）。

存在 data/settings.json，进程内缓存，改完立即生效，重启也保留。
"""
import json
import os
import threading

_LOCK = threading.Lock()
_CACHE = None

_PATH = os.path.join("data", "settings.json")

DEFAULTS = {
    "allow_register": True,
    # 新玩家欢迎邮件模板（发送时按这个填）
    "welcome_mail": {
        "sender": "aac",
        "title": "of-ps",
        "content": "",
        "overdue_day": 3650,
        "items": [[108, 1488891]],
    },
}


def _path() -> str:
    db_path = ""
    try:
        from config import Config

        db_path = str(getattr(Config, "DB_PATH", "") or "")
    except Exception:            # noqa: BLE001
        db_path = ""
    if db_path:
        folder = os.path.dirname(db_path) or "."
        return os.path.join(folder, "settings.json")
    return _PATH


def load() -> dict:
    global _CACHE
    with _LOCK:
        if _CACHE is not None:
            return _CACHE
        data = json.loads(json.dumps(DEFAULTS))
        try:
            with open(_path(), encoding="utf-8") as fp:
                raw = json.load(fp)
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if k == "welcome_mail" and isinstance(v, dict):
                        data["welcome_mail"].update(v)
                    else:
                        data[k] = v
        except FileNotFoundError:
            pass
        except Exception as exc:            # noqa: BLE001
            print("settings load failed:", exc)
        _CACHE = data
        return _CACHE


def save(**kwargs) -> dict:
    global _CACHE
    data = load()
    with _LOCK:
        for k, v in kwargs.items():
            if k == "welcome_mail" and isinstance(v, dict):
                data["welcome_mail"].update(v)
            else:
                data[k] = v
        try:
            path = _path()
            folder = os.path.dirname(path)
            if folder and not os.path.isdir(folder):
                os.makedirs(folder, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fp:
                json.dump(_CACHE, fp, ensure_ascii=False, indent=2)
        except Exception as exc:            # noqa: BLE001
            print("settings save failed:", exc)
        return _CACHE


def allow_register() -> bool:
    return bool(load().get("allow_register", True))


def welcome_mail() -> dict:
    return dict(load().get("welcome_mail") or DEFAULTS["welcome_mail"])
