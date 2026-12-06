"""满星角色碎片清理与星砂兑换。"""

from config import Config
from utils import db, item_mgr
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


def gacha_dust(character_id, star):
    """满星四/五星角色返回本次招募转换量；其他情况返回0。"""
    maximum = max_star(character_id)
    if not maximum or star < maximum:
        return 0
    item = find_row("Item", "item", character_id)
    return Config.FULL_STAR_GACHA_DUST.get(item.get("quality"), 0) if item else 0


def convert_fragments(player_id, character, *, pack_notice=None, rsp_items=None):
    """清空该满星角色持有的碎片，返回实际发放的星砂数量；可重复调用。"""
    if not is_full_star(character):
        return 0
    row = find_row("Character", "character", character.character_id)
    item = find_row("Item", "item", character.character_id)
    fragment = row.get("repeat_item_i_d") if row else None
    rate = Config.FULL_STAR_FRAGMENT_DUST.get(item.get("quality"), 0) if item else 0
    if not isinstance(fragment, (int, str)) or not fragment or not rate:
        return 0
    fragment = int(fragment)
    with db.player_scope(player_id):
        count = item_mgr.get_num(player_id, fragment)
        if count <= 0:
            return 0
        if not item_mgr.consume_items(player_id, [(fragment, count)], pack_notice=pack_notice):
            return 0
        item_mgr.grant_single_item(
            player_id, Config.FULL_STAR_DUST_ITEM_ID, count * rate,
            pack_notice=pack_notice, rsp_items=rsp_items,
        )
        return count * rate
