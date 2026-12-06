"""世界等级使用 Level.world_level.level；无 level 的基础配置对应 0 级。"""

import random
from config import Config
from proto.net_pb2 import Achieve
import utils.db as db
from utils.res_loader import find_row, table_rows
from utils.equipment_pool import item_qualities


def config(level):
    return next(
        (row for row in table_rows("Level", "world_level")
         if isinstance(row, dict) and row.get("level", 0) == level), None,
    )


def requirements_met(player_id, level):
    row = config(level)
    if row is None:
        return False
    if level == 0:
        return True
    conditions = row.get("world_level_info")
    if not isinstance(conditions, (list, tuple)) or not conditions:
        return False
    ids = [info["achieve_i_d"] for info in conditions
           if isinstance(info, dict) and info.get("achieve_i_d")]
    if len(ids) != len(conditions):
        return False
    records = db.get_achievement_records(player_id, ids)
    for achieve_id in ids:
        target = find_row("Achieve", "achieve", achieve_id)
        if target is None or not records.get(achieve_id):
            return False
        if Achieve.FromString(records[achieve_id]).count < target.get("count_param", 1):
            return False
    return True


def equipment_level_cap(level, player_level):
    maximum = Config.WORLD_EQUIPMENT_LEVEL_CAPS[level]
    if level == 3 and player_level < 39:
        maximum = 69
    elif level == 4 and player_level < 42:
        maximum = 79
    return min(maximum, Config.EQUIPMENT_MAX_LEVEL)


def box_currency_count(count, level):
    return count * (100 + 25 * level) // 100


def equipment_candidates(candidates, level):
    """按原候选池等概率为基线，相对增加紫及以上的命中概率。"""
    bonus = Config.WORLD_EQUIPMENT_HIGH_QUALITY_BONUS[level]
    if not bonus:
        return candidates
    qualities = item_qualities()
    high = [iid for iid in candidates if qualities.get(iid, 0) >= 3]
    low = [iid for iid in candidates if qualities.get(iid, 0) < 3]
    if not high or not low:
        return candidates
    chance = min(1.0, len(high) / len(candidates) * (1 + bonus))
    return high if random.random() < chance else low
