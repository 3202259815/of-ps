"""跳过任务时统一完成教程计数和客户端引导档案。"""

import time

from config import Config
from utils import db
from utils.res_loader import table_rows

# 现有抓包中的TutorialReq编号；后续新编号仍由TutorialReq正常记录。
_TUTORIAL_IDS = (*range(1, 25), *range(100, 121), *range(122, 127), 144, 145)
_ARCHIVE_KEYS = ("BeginnerGuideKey", "首次抽卡", "BlessingTreeTutotal", "回溯提示")


def skipped(player_id):
    """全服跳过开关或该玩家执行过全部任务完成命令。"""
    return Config.SKIP_QUESTS or db.has_claimed(player_id, "tutorial_skip", "all")


def archive_value(key, value, player_id=None):
    if not Config.SKIP_QUESTS and (player_id is None or not skipped(player_id)):
        return value
    if key.startswith("引导图片_"):
        return "已显示"
    if key == "BeginnerGuideKey":
        completed = {row["i_d"] for row in table_rows("Guide", "guide")
                     if isinstance(row, dict) and row.get("i_d")}
        if isinstance(value, str):
            for group in value.split(";"):
                completed.update(int(i) for i in group.split(",") if i)
        return ",".join(str(i) for i in sorted(completed)) + ";"
    if key in ("首次抽卡", "BlessingTreeTutotal"):
        return "1"
    if key == "回溯提示":
        stamp = value.split("_")[0] if isinstance(value, str) and value else str(int(time.time()))
        return stamp + "_1"
    return value


def complete_all(player_id, force=False):
    if not force and not skipped(player_id):
        return
    with db.player_scope(player_id):
        if force:
            db.try_claim(player_id, "tutorial_skip", "all")
        tutorial_ids = set(_TUTORIAL_IDS)
        tutorial_ids.update(db.get_tutorial_ids(player_id))
        db.complete_tutorials(player_id, sorted(tutorial_ids))
        for key in _ARCHIVE_KEYS:
            stored = db.get_archive_entry(player_id, key)
            value = archive_value(key, stored, player_id)
            if value != stored:
                db.set_archive_entry(player_id, key, value)
