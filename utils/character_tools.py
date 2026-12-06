"""角色存档和装备请求使用工具实例，场景模型使用物品模板。"""

from proto.net_pb2 import ItemDetail
from utils import db
from utils.res_loader import find_row


TOOL_APPEARANCE_FIELDS = {
    4: "collection_gloves_instance_id", 5: "logging_axe_instance_id",
    6: "mining_hammer_instance_id", 7: "insect_net_instance_id",
    8: "water_bottle_instance_id", 18: "fishing_rod_instance_id",
    21: "vehicle_instance_id", 22: "shovel_instance_id",
}


def find_tool(player_id, value, preferred=0):
    """优先按实例查找，兼容旧调用方传入已拥有工具的模板 ID。"""
    blob = db.get_item_detail(player_id, instance_id=value) if value else None
    if blob:
        detail = ItemDetail.FromString(blob)
        if detail.main_item.WhichOneof("item") != "weapon":
            return None
        weapon = detail.main_item.weapon
        row = find_row("Weapon", "weapon", weapon.weapon_id)
        return weapon if row and row.get("new_weapon_system_type") == 6 else None
    row = find_row("Weapon", "weapon", value)
    if row is None or row.get("new_weapon_system_type") != 6:
        return None
    matches = []
    for blob in db.get_item_detail(player_id, table="items_s"):
        detail = ItemDetail.FromString(blob)
        if detail.main_item.WhichOneof("item") == "weapon":
            weapon = detail.main_item.weapon
            if weapon.instance_id and weapon.weapon_id == value:
                matches.append(weapon)
    return next((weapon for weapon in matches if weapon.instance_id == preferred),
                matches[0] if matches else None)


def scene_tool_id(player_id, value):
    """只读转换实例为模板；旧存档中的模板值保持可显示。"""
    if not value:
        return 0
    blob = db.get_item_detail(player_id, instance_id=value)
    if blob:
        detail = ItemDetail.FromString(blob)
        if detail.main_item.WhichOneof("item") == "weapon":
            return detail.main_item.weapon.weapon_id
        return 0
    row = find_row("Weapon", "weapon", value)
    return value if row and row.get("new_weapon_system_type") == 6 else 0


def owned_shovels(player_id):
    result = []
    for blob in db.get_item_detail(player_id, table="items_s"):
        detail = ItemDetail.FromString(blob)
        if detail.main_item.WhichOneof("item") != "weapon":
            continue
        weapon = detail.main_item.weapon
        if weapon.instance_id and find_row("Shovel", "shovel", weapon.weapon_id) is not None:
            result.append(weapon)
    return result


def find_shovel(player_id, value, preferred=0):
    weapons = owned_shovels(player_id)
    exact = next((weapon for weapon in weapons if weapon.instance_id == value), None)
    if exact is not None:
        return exact
    matches = [weapon for weapon in weapons if weapon.weapon_id == value]
    return next((weapon for weapon in matches if weapon.instance_id == preferred),
                matches[0] if matches else None)


def restore_shovel(player_id, character):
    """补回旧存档中已在使用、但试衣间槽位为空或仍为模板 ID 的铲子。"""
    appearance = character.character_appearance
    selected = appearance.shovel_instance_id or character.gather_weapon
    shovel = find_shovel(player_id, selected) if selected else None
    if shovel is not None and appearance.shovel_instance_id != shovel.instance_id:
        appearance.shovel_instance_id = shovel.instance_id
        db.set_character(player_id, character.character_id, character.SerializeToString())
    return character
