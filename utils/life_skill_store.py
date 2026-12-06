# 生活技能等级持久化层
# 已迁移到 utils/db.py 的 life_skills 表, 服务器重启不丢失

import utils.db as db
from config import Config
from utils.res_loader import table_rows


def skill_config(life_type, skill_id):
    """返回逐级配置、生活等级键和材料键；未知类型/技能返回空配置。"""
    config = Config.LIFE_SKILL_LEVEL_UP_SKILL_TABLES.get(life_type)
    if not config:
        return (), None, None
    resource, table, items_key, level_key, needs_key = config
    for row in table_rows(resource, table):
        if not isinstance(row, dict) or row.get("i_d") != skill_id:
            continue
        levels = row.get(items_key)
        if not isinstance(levels, (list, tuple)):
            return (), level_key, needs_key
        return tuple(entry for entry in levels if isinstance(entry, dict)), level_key, needs_key
    return (), level_key, needs_key


def fill_skills(player_id, life_type, target):
    """把持久化的完整技能快照写入 repeated SingleLifeSkillInfo。"""
    for skill_id, (level, start_time) in sorted(get_skills(player_id, life_type).items()):
        target.add(skill_id=skill_id, lv=level, start_study_time=start_time)


def get_skills(player_id, life_type):
    """返回该玩家该生活类型的技能字典"""
    skills = db.get_life_skills(player_id, life_type)
    if skills is None:
        skills = {}
    return skills


def set_skills(player_id, life_type, skills):
    """持久化技能数据"""
    db.set_life_skills(player_id, life_type, skills)
