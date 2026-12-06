"""控制台和聊天共用的任务状态操作，不触发奖励或自动推进下一环。"""

from config import Config
from network.msg_id import MsgId
from proto.net_pb2 import Achieve, AchieveNotice, Chapter, FlagUnLockRemoveNotice, Quest, QuestNotice, QuestStatus, StatusCode
from utils import db, flag_config, flag_state, tutorial_state
from utils.res_loader import table_rows


def quest_rows(selector):
    rows = [row for row in table_rows("Quest", "quest")
            if isinstance(row, dict) and row.get("i_d")]
    return rows if selector == "all" else [row for row in rows if row["i_d"] == selector]


def _conditions(rows):
    groups = {row["i_d"]: row for row in table_rows("Quest", "condition_set_group")
              if isinstance(row, dict) and row.get("i_d")}
    targets = {row["i_d"]: int(row.get("count_param") or 1)
               for row in table_rows("Achieve", "achieve")
               if isinstance(row, dict) and row.get("i_d")}
    result = {}
    for row in rows:
        group = groups.get(row.get("condition_set_group_i_d"))
        entries = group.get("quest_condition_set") if group else None
        ids = []
        if isinstance(entries, (list, tuple)):
            for entry in entries:
                values = entry.get("achieve_condition_i_d") if isinstance(entry, dict) else None
                if isinstance(values, (list, tuple)):
                    ids.extend(value for value in values if value)
        result[row["i_d"]] = [(aid, targets.get(aid, 1)) for aid in dict.fromkeys(ids)]
    return result


def _sync_stories(player_id, selected_ids):
    """剧情领取记录与整条任务链一致，避免重置后仍显示剧情已完成。"""
    rows = quest_rows("all")
    by_id = {row["i_d"]: row for row in rows}
    chains = {}
    for row in rows:
        chains.setdefault(row.get("quest_group", row["i_d"]), set()).add(row["i_d"])
    chapters = {}
    story_chapters = {}
    for row in table_rows("Story", "story_chapter"):
        values = row.get("story_list") if isinstance(row, dict) else None
        if isinstance(values, (list, tuple)):
            for story_id in values:
                story_chapters[story_id] = row["i_d"]
    for blob in db.get_chapter(player_id):
        chapter = Chapter.FromString(blob)
        chapters[chapter.chapter_id] = chapter
    stored = {qid: Quest.FromString(blob) for qid, blob in db.get_quest_records(player_id, by_id).items()}
    changed = set()
    for story in table_rows("Story", "story"):
        if not isinstance(story, dict) or not story.get("i_d"):
            continue
        head = by_id.get(story.get("quest_i_d"))
        if head is None:
            continue
        chain = chains.get(head.get("quest_group", head["i_d"]), {head["i_d"]})
        if not chain.intersection(selected_ids):
            continue
        chapter_id = story_chapters.get(story["i_d"], 0)
        chapter = chapters.setdefault(chapter_id, Chapter(chapter_id=chapter_id))
        rewarded = set(chapter.rewarded_story_ids)
        complete = all(qid in stored and stored[qid].status == QuestStatus.QuestStatus_Finish
                       and stored[qid].complete_count > 0 for qid in chain)
        if complete and story["i_d"] not in rewarded:
            chapter.rewarded_story_ids.append(story["i_d"])
            changed.add(chapter_id)
        elif not complete and story["i_d"] in rewarded:
            rewarded.remove(story["i_d"])
            del chapter.rewarded_story_ids[:]
            chapter.rewarded_story_ids.extend(sorted(rewarded))
            changed.add(chapter_id)
    for chapter_id in changed:
        db.set_chapter(player_id, chapter_id, chapters[chapter_id].SerializeToString())


def apply(session, rows, completed, all_quests=False):
    """0 删除任务；1 设置Finish及完成次数，全部任务同时完成教程。返回任务数。"""
    with db.player_scope(session.player_id):
        conditions = _conditions(rows)
        ids = [row["i_d"] for row in rows]
        previous = db.get_quest_records(session.player_id, ids)
        notice = QuestNotice(status=StatusCode.StatusCode_OK)
        progress = AchieveNotice(status=StatusCode.StatusCode_OK)
        status = QuestStatus.QuestStatus_Finish if completed else QuestStatus.QuestStatus_Locked
        saved = []
        condition_targets = {}
        if not isinstance(getattr(session, "quests", None), dict):
            session.quests = {}
        for row in rows:
            qid = row["i_d"]
            quest = Quest.FromString(previous[qid]) if qid in previous else Quest(quest_id=qid)
            quest.status = status
            quest.complete_count = max(1, quest.complete_count) if completed else 0
            quest.bonus_times = quest.bonus_times or 1
            del quest.conditions[:]
            for aid, target in conditions[qid]:
                quest.conditions.add(condition_id=aid, progress=target if completed else 0, status=status)
                condition_targets[aid] = target
            session.quests.pop(qid, None)
            notice.quests.add().CopyFrom(quest)
            if completed:
                saved.append((qid, quest.SerializeToString()))
        if completed:
            db.set_quest_records(session.player_id, saved)
            for aid, target in condition_targets.items():
                achieve = Achieve(achieve_id=aid, count=target)
                db.set_achieve(session.player_id, aid, achieve.SerializeToString())
                db.mark_achievement_complete(session.player_id, aid)
                progress.achieves.add().CopyFrom(achieve)
        else:
            db.delete_quests(session.player_id, ids)
            db.reset_achievement_records(session.player_id, condition_targets)
            for aid in condition_targets:
                progress.achieves.add(achieve_id=aid)
        _sync_stories(session.player_id, set(ids))
        if completed and all_quests:
            tutorial_state.complete_all(session.player_id, force=True)
        visible = flag_state.get_ids(session.player_id, Config.SCENE_FLAGS_NS)
        removed = visible.intersection(flag_config.flag_ids_for_conditions(condition_targets))
        if removed:
            flag_state.remove_scene_flags(session.player_id, removed)
            session.send(MsgId.FlagUnLockRemoveNotice,
                         FlagUnLockRemoveNotice(status=StatusCode.StatusCode_OK, flag_ids=sorted(removed)), 0)
        if progress.achieves:
            session.send(MsgId.AchieveNotice, progress, 0)
        if notice.quests:
            session.send(MsgId.QuestNotice, notice, 0)
        return len(ids)
