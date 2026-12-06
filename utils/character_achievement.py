"""角色纪念日进阶奖励组的配置与购买；调用方统一使用商店购买锁。"""

from proto.net_pb2 import Character, StatusCode
import utils.db as db
from utils import achieve_track, item_mgr, shop_state
from utils.res_loader import find_row, table_rows


def restore_rewards(player_id, character):
    """合并角色快照和持久化领奖记录，修复旧快照丢失的客户端领奖状态。"""
    prefix = f"{character.character_id}:"
    changed = False
    for system, field in (("chr_badge", "rewarded_achievement_id_lst"),
                          ("chr_achieve", "reward_index_lst")):
        values = getattr(character, field)
        recorded = {
            int(key[len(prefix):]) for key in db.get_claimed(player_id, system)
            if key.startswith(prefix)
        }
        missing = sorted(recorded - set(values))
        if missing:
            values.extend(missing)
            changed = True
    if changed:
        db.set_character(player_id, character.character_id, character.SerializeToString())
    return character


def sync_progress(session, character_id):
    """按现有等级和突破上限补回纪念日条件，不依赖再次升级事件。"""
    blobs = db.get_characters(session.player_id, character_id)
    if not blobs:
        return
    character = Character.FromString(blobs[0])
    config = find_row("Character", "character", character_id)
    rule = find_row("Character", "level_rule", config.get("rule_i_d")) if config else None
    stages = rule.get("level_rule_info") if rule else None
    breaks = 0
    if isinstance(stages, (list, tuple)):
        breaks = sum(
            1 for stage in stages
            if isinstance(stage, dict) and stage.get("top_max_level")
            and int(stage["top_max_level"]) <= character.max_level
        )
    with achieve_track.batch(session):
        for entry in db.get_character_achievement_lst(session.player_id, character_id) or ():
            if not isinstance(entry, dict) or not entry.get("achieve_i_d"):
                continue
            condition = find_row("Achieve", "achieve", entry["achieve_i_d"])
            if condition is None:
                continue
            kind = condition.get("new_achieve_condition")
            if kind == 35:
                achieve_track.update_progress(session, entry["achieve_i_d"], character.level)
            elif kind == 90:
                achieve_track.update_progress(session, entry["achieve_i_d"], breaks)


def character_for_shop(shop_id):
    return next(
        (row for row in table_rows("Character", "character")
         if isinstance(row, dict) and row.get("shop_i_d") == shop_id),
        None,
    )


def payment_config(character_id, grid_id=None):
    character = find_row("Character", "character", character_id)
    if character is None or not character.get("shop_i_d"):
        return None
    shop = find_row("Shop", "grid", character["shop_i_d"])
    grids = shop.get("items") if shop is not None else None
    if not isinstance(grids, (list, tuple)) or not grids:
        return None
    source = next(
        (row for row in grids if isinstance(row, dict) and row.get("grid_i_d")
         and (grid_id is None or row["grid_i_d"] == grid_id)), None,
    )
    if source is None or not source.get("shop_pool_i_d"):
        return None
    pool = find_row("Shop", "pool", source["shop_pool_i_d"])
    items = pool.get("items") if pool is not None else None
    if not isinstance(items, (list, tuple)) or not items:
        return None
    product = items[0]
    if not isinstance(product, dict):
        return None
    grid = dict(source, pool_index=product.get("index", 1))
    currencies = product.get("shop_currency_item")
    if not isinstance(currencies, (list, tuple)) or not currencies:
        return None
    costs = []
    for currency in currencies:
        if not isinstance(currency, dict) or "price" not in currency:
            return None
        item_id, price = int(currency.get("currency_i_d", 101)), int(currency["price"])
        if item_id <= 0 or price < 0:
            return None
        costs.append((item_id, price))
    return grid, costs


def unlock_payment(player_id, character_id, pack_notice, grid_id=None):
    """购买该角色的一整组进阶奖励；已解锁不再扣费，奖励由领奖请求领取。"""
    characters = db.get_characters(player_id, character_id)
    if not characters:
        return StatusCode.StatusCode_BAD_REQ, None, None
    config = payment_config(character_id, grid_id)
    if config is None:
        return StatusCode.StatusCode_CFG_NOT_FOUND, None, None
    grid, costs = config
    character = Character.FromString(characters[0])
    if not character.is_unlock_payment:
        if not item_mgr.consume_items(player_id, costs, pack_notice=pack_notice):
            return StatusCode.StatusCode_ITEM_NOT_ENOUGH, None, grid
        character = db.unlock_character_payment(
            player_id, character_id, grid["shop_pool_i_d"], shop_state.limit_period(grid)
        )
    return StatusCode.StatusCode_OK, character, grid
