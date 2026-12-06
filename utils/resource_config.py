"""客户端资源配置的只读访问；缺失配置显式报错，脏数字直接向上传播。"""

from utils.res_loader import find_row, table_rows


class ResourceValue:
    """延迟到资源加载后读取，保留 Config 属性的调用方式及测试覆盖能力。"""

    def __init__(self, reader, *args):
        self.reader = reader
        self.args = args

    def __get__(self, instance, owner=None):
        return self.reader(*self.args)


def global_values(key):
    for row in table_rows("GlobalConfig", "config"):
        if not isinstance(row, dict) or row.get("key") != key:
            continue
        values = row.get("values")
        if not isinstance(values, (list, tuple)) or not values:
            raise ValueError(f"GlobalConfig.{key}: missing values")
        return values
    raise ValueError(f"GlobalConfig.{key}: missing configuration")


def global_ints(key):
    values = global_values(key)
    if not all(isinstance(value, (int, str)) for value in values):
        raise ValueError(f"GlobalConfig.{key}: expected integer values")
    return tuple(int(value) for value in values)


def global_int(key):
    return global_ints(key)[0]


def global_percent(key):
    value = global_values(key)[0]
    if not isinstance(value, (int, float, str)):
        raise ValueError(f"GlobalConfig.{key}: expected numeric value")
    return float(value) * 100


def global_costs(key, size=2):
    result = []
    for value in global_values(key):
        if not isinstance(value, str):
            raise ValueError(f"GlobalConfig.{key}: expected colon-separated values")
        parts = value.split(":")
        if len(parts) != size:
            raise ValueError(f"GlobalConfig.{key}: expected {size} fields")
        result.append(tuple(int(part) for part in parts))
    return tuple(result)


def global_cost(key, size=2):
    return global_costs(key, size)[0]


def part_time_bonuses():
    bonuses = tuple(global_ints(f"DayFiveQuestBonus{index}") for index in range(1, 4))
    if any(len(bonus) != 3 for bonus in bonuses):
        raise ValueError("GlobalConfig.DayFiveQuestBonus: expected multiplier, limit and weight")
    return bonuses


def dungeon_reward_multipliers():
    return tuple(range(1, global_int("Dungeon_Vitality_Max_Count") + 1))


def fashion_wish_rate(index):
    return global_ints("Gacha_OptionalUp_Param")[index] / 100


def single_row_id(resource, table):
    rows = table_rows(resource, table)
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError(f"{resource}.{table}: expected a single configured template")
    row_id = rows[0].get("i_d")
    if not isinstance(row_id, (int, str)) or not row_id:
        raise ValueError(f"{resource}.{table}: missing template ID")
    return int(row_id)


def table_int(resource, table, row_id, field):
    row = find_row(resource, table, row_id)
    value = row.get(field) if row else None
    if not isinstance(value, (int, str)):
        raise ValueError(f"{resource}.{table}[{row_id}]: missing integer field {field}")
    return int(value)
