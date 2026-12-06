"""满星角色碎片清理与兑换；奖励物品及数量取 GlobalConfig。"""

from utils import db, item_mgr
from utils.resource_config import global_cost
from utils.res_loader import find_row


def max_star(character_id):
    row = find_row("Character", "character_star", character_id)
    levels = row.get("star_info") if row else None
    if not isinstance(levels, (list, tuple)) or not levels:
        return 0
    return max((int(level["star"]) for level in levels
                if isinstance(level, dict) and isinstance(level.get("star"), (int, str))), default=0)


def is_full_star(character):
    maximum = max_star(character.character_id)
    return bool(maximum and character.star >= maximum)


def gacha_reward(character_id, star):
    """满星角色返回本次招募的(物品ID, 数量)；其他情况返回None。"""
    maximum = max_star(character_id)
    if not maximum or star < maximum:
        return None
    item = find_row("Item", "item", character_id)
    if item is None:
        return None
    return global_cost(f"Gacha_Character_FullStarQuality{item.get('quality', 0)}_Reward")


def convert_fragments(player_id, character, *, pack_notice=None, rsp_items=None):
    """清空该满星角色持有的碎片，返回实际发放的兑换物数量；可重复调用。"""
    if not is_full_star(character):
        return 0
    row = find_row("Character", "character", character.character_id)
    item = find_row("Item", "item", character.character_id)
    fragment = row.get("repeat_item_i_d") if row else None
    if not isinstance(fragment, (int, str)) or not fragment or item is None:
        return 0
    reward_id, rate = global_cost(f"Character_FullStarQuality{item.get('quality', 0)}_Exchange")
    if not reward_id or rate <= 0:
        return 0
    fragment = int(fragment)
    with db.player_scope(player_id):
        count = item_mgr.get_num(player_id, fragment)
        if count <= 0:
            return 0
        if not item_mgr.consume_items(player_id, [(fragment, count)], pack_notice=pack_notice):
            return 0
        item_mgr.grant_single_item(
            player_id, reward_id, count * rate,
            pack_notice=pack_notice, rsp_items=rsp_items,
        )
        return count * rate
