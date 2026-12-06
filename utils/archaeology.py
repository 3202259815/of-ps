"""考古图鉴资格和成就进度，查询与领奖使用同一份收藏记录。"""

from config import Config
from proto.net_pb2 import EArchaeologyType, ItemDetail
from utils import db
from utils.res_loader import find_row, table_rows


def collection_rows(archaeology_type):
    """只返回有登记奖励的收藏品；书籍章节不是独立收藏品。"""
    table = Config.TREASURE_ILLUSTRATION_REWARD_TYPE_TABLES.get(archaeology_type)
    if not table:
        return ()
    return tuple(
        row for row in table_rows(table[0], table[1])
        if isinstance(row, dict) and row.get("i_d") and row.get("collection_i_d")
    )


def collection_row(archaeology_type, entry_id):
    """请求兼容配置行 ID 或物品 ID，存储统一使用配置行 ID。"""
    for row in collection_rows(archaeology_type):
        if entry_id in (row["i_d"], row.get("item_i_d")):
            return row
    return None


def rewarded_ids(player_id, archaeology_type):
    """兼容旧的两种 ID 写法，防止别名重复领取。"""
    prefix = f"{archaeology_type}:"
    result = set()
    for key in db.get_claimed(player_id, "treasure_illustration"):
        if not key.startswith(prefix):
            continue
        row = collection_row(archaeology_type, int(key[len(prefix):]))
        if row is not None:
            result.add(row["i_d"])
    return sorted(result)


def collection_requirements(row):
    """家具/器皿按资源配置收集碎片；其他类型没有碎片兑换消耗。"""
    entries = row.get("items")
    if not isinstance(entries, (list, tuple)):
        return ()
    return tuple(
        (entry["furniture_fragment_i_d"], entry["need_item_count"])
        for entry in entries if isinstance(entry, dict)
        and entry.get("furniture_fragment_i_d") and entry.get("need_item_count", 0) > 0
    )


def inventory(player_id):
    """历史物品模板集合和当前堆叠库存，支持导入账号没有 got_ids 的情况。"""
    known_items = {int(key) for key in db.get_claimed(player_id, "got_ids")}
    quantities = {}
    for blob in db.get_item_detail(player_id):
        detail = ItemDetail.FromString(blob)
        item = detail.main_item
        kind = item.WhichOneof("item")
        if kind is not None and (kind != "base_item" or item.base_item.num > 0):
            known_items.add(item.item_id)
        if kind == "base_item":
            quantities[item.item_id] = quantities.get(item.item_id, 0) + max(0, item.base_item.num)
    for item_id, count in db.get_archaeology_counts(player_id).items():
        if count > 0:
            known_items.add(item_id)
    return known_items, quantities


def collected_ids(player_id):
    """按类别返回已收集种类；完整书籍需要全部章节，家具/器皿需要足量碎片。"""
    known_items, quantities = inventory(player_id)
    chapters = {}
    for row in table_rows("Book", "book"):
        if isinstance(row, dict) and row.get("book_i_d") and row.get("item_i_d"):
            chapters.setdefault(row["book_i_d"], set()).add(row["item_i_d"])
    result = {}
    for kind in Config.TREASURE_ILLUSTRATION_INFO_ALL_TYPES:
        entries = set(rewarded_ids(player_id, kind))
        for row in collection_rows(kind):
            requirements = collection_requirements(row)
            book_chapters = chapters.get(row["i_d"], set()) if kind == EArchaeologyType.EArchaeologyType_Book else set()
            if (row.get("item_i_d", row["i_d"]) in known_items
                    or (requirements and all(quantities.get(iid, 0) >= count for iid, count in requirements))
                    or (book_chapters and all(item_id in known_items for item_id in book_chapters))):
                entries.add(row["i_d"])
        result[kind] = entries
    return result


def achieve_config(achieve_id):
    """返回 (类别, 奖励池, 所需收集种类数)，未知/缺失配置返回 None。"""
    for group in table_rows("ArchaeologyAchieve", "archaeology_achieve"):
        if not isinstance(group, dict):
            continue
        entries = group.get("items")
        if not isinstance(entries, (list, tuple)):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("achieve_i_d") != achieve_id:
                continue
            condition = find_row("Achieve", "achieve", achieve_id)
            if condition is None or not condition.get("count_param") or not entry.get("reward_i_d"):
                return None
            return group.get("new_archaeology_type", 0), entry["reward_i_d"], condition["count_param"]
    return None
