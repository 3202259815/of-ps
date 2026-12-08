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
    "bot_replies": [],
    "bot_greeting": {"enabled": True, "text": "欢迎回来，今天也要记得找我签到哦～"},
    "welcome_mail": {
        "sender": "aac",
        "title": "of-ps",
        "content": "",
        "overdue_day": 3650,
        "items": [[108, 1488891]],
    },
    # 商店：分类名 -> 单价（单位见 shop_currency，默认祈愿石 125）
    "shop_prices": {},
    "shop_currency": 125,
    "shop_default_price": 100,
    "shop_qty": {},
    "shop_item_prices": {},
    "shop_item_qty": {},
    # 商店：下架的分类名 / 下架的物品 id（值为 1 表示下架）
    "shop_cats_off": {},
    "shop_items_off": {},
    "shop_give": {},
    "shop_give_off": {},
    # 签到助手：每日签到发放的祈愿石数量（默认 100）
    "bot_checkin_num": 100,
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


def bot_greeting():
    data = load()
    g = data.get("bot_greeting") or {}
    return {"enabled": bool(g.get("enabled", True)), "text": str(g.get("text") or "")}


def bot_replies():
    data = load()
    out = []
    for it in (data.get("bot_replies") or []):
        kw = str(it.get("keyword") or "").strip()
        rp = str(it.get("reply") or "")
        if kw and rp:
            out.append({"keyword": kw, "reply": rp})
    return out


def shop_currency() -> int:
    """商店结算用的物品 id（默认 125 祈愿石）。"""
    try:
        return int(load().get("shop_currency", 125))
    except Exception:            # noqa: BLE001
        return 125


def shop_default_price() -> int:
    try:
        return int(load().get("shop_default_price", 100))
    except Exception:            # noqa: BLE001
        return 100


def shop_prices() -> dict:
    """分类名 -> 单价；只保留能转成非负整数的项。"""
    raw = load().get("shop_prices") or {}
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                price = int(v)
            except Exception:            # noqa: BLE001
                continue
            if price >= 0:
                out[str(k)] = price
    return out


def shop_price_of(category: str) -> int:
    return shop_prices().get(str(category), shop_default_price())


def _int_map(key, minimum=0):
    raw = load().get(key) or {}
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                n = int(v)
            except Exception:            # noqa: BLE001
                continue
            if n >= minimum:
                out[str(k)] = n
    return out


def shop_item_prices() -> dict:
    """物品 id -> 单独单价（没设置就不在表里）。"""
    out = {}
    for k, v in _int_map("shop_item_prices").items():
        if str(k).strip().isdigit():
            out[int(k)] = v
    return out


def shop_qty() -> dict:
    """分类名 -> 每份数量（>=1，默认 1）。"""
    return {k: max(1, v) for k, v in _int_map("shop_qty", 1).items()}


def shop_item_qty() -> dict:
    out = {}
    for k, v in _int_map("shop_item_qty", 1).items():
        if str(k).strip().isdigit():
            out[int(k)] = max(1, v)
    return out


def shop_qty_of(category: str) -> int:
    return max(1, shop_qty().get(str(category), 1))


def shop_price_for(category: str, item_id=None) -> int:
    """单品单独价优先，否则分类价。"""
    if item_id is not None:
        own = shop_item_prices().get(int(item_id))
        if own is not None:
            return own
    return shop_price_of(category)


def shop_qty_for(category: str, item_id=None) -> int:
    """单品每份数量优先，否则分类每份数量（默认 1）。"""
    if item_id is not None:
        own = shop_item_qty().get(int(item_id))
        if own is not None:
            return own
    return shop_qty_of(category)


# ----------------------------------------------------------------- 上下架

def shop_cats_off() -> dict:
    """已下架的分类：{分类名: 1}"""
    raw = load().get("shop_cats_off") or {}
    return {str(k): 1 for k, v in raw.items() if v}


def shop_items_off() -> dict:
    """已下架的单品：{物品 id: 1}"""
    raw = load().get("shop_items_off") or {}
    out = {}
    for k, v in raw.items():
        if not v:
            continue
        kk = str(k).strip()
        if kk.isdigit():
            out[int(kk)] = 1
    return out


def cat_on(category: str) -> bool:
    return str(category) not in shop_cats_off()


def item_on(category: str, item_id) -> bool:
    if not cat_on(category):
        return False
    try:
        iid = int(item_id)
    except Exception:            # noqa: BLE001
        return False
    return iid not in shop_items_off()


def bot_checkin_num() -> int:
    """每日签到发放的祈愿石数量。"""
    try:
        n = int(load().get("bot_checkin_num", 100))
    except Exception:            # noqa: BLE001
        n = 100
    return n if n >= 1 else 100


def shop_give_items():
    """{物品ID(int): 1} —— 这些商品结算时不发邮件附件，直接用 give 发放。"""
    out = {}
    for k, v in _int_map("shop_give", 0).items():
        try:
            out[int(k)] = v
        except Exception:            # noqa: BLE001
            continue
    return out


def shop_give_off():
    """{物品ID(int): 1} —— 后台显式关掉「直发」的商品（角色默认直发，可被这里改成邮件）。"""
    out = {}
    for k, v in _int_map("shop_give_off", 0).items():
        try:
            out[int(k)] = v
        except Exception:            # noqa: BLE001
            continue
    return out


def give_item(item_id):
    """该商品是否走「直接发放」通道（仅看显式开启的列表）。"""
    try:
        return int(item_id) in shop_give_items()
    except Exception:
        return False


def give_flag(item_id):
    """三态：1=直发，0=邮件，None=没设置（由调用方按默认值决定）。"""
    try:
        iid = int(item_id)
    except Exception:                # noqa: BLE001
        return None
    if iid in shop_give_items():
        return 1
    if iid in shop_give_off():
        return 0
    return None
