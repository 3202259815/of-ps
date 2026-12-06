"""染色保存后刷新实际使用该方案的场景角色。"""

from proto.net_pb2 import Character, SceneActionType, ServerSceneSyncDataNotice, StatusCode
from server.scene_data import scene_lock, up_scene_action
from utils import db
from utils.pb_create import _in_use_outfit_preset, make_SceneCharacterOutfitPreset


OUTFIT_SLOTS = (
    "hat", "hair", "clothes", "ornament", "pend_top", "pend_chest",
    "pend_pelvis", "pend_up_face", "pend_down_face", "pend_left_hand",
    "pend_right_hand", "pend_left_foot", "pend_right_foot",
)


def sync_saved_dye(session, outfit_id, scheme_index):
    notice = ServerSceneSyncDataNotice(status=StatusCode.StatusCode_OK)
    entry = notice.data.add(player_id=session.player_id)
    placements = db.get_placements(session.player_id) if (
        session.scene_id == 9999 and session.channel_id == session.player_id
    ) else {}
    with scene_lock(session):
        team = session.scene_player.team
        visible = {getattr(team, slot).char_id for slot in ("char1", "char2", "char3")}
        visible.update(placements.values())
        fashion = None
        for char_id in sorted(visible - {0}):
            blobs = db.get_characters(session.player_id, char_id)
            if not blobs:
                continue
            character = Character.FromString(blobs[0])
            preset = _in_use_outfit_preset(character)
            if preset is None or not any(
                getattr(preset, slot) == outfit_id
                and getattr(preset, slot + "_dye_scheme_index") == scheme_index
                for slot in OUTFIT_SLOTS
            ):
                continue
            updated = make_SceneCharacterOutfitPreset(session.player_id, preset)
            for slot in ("char1", "char2", "char3"):
                member = getattr(team, slot)
                if member.char_id != char_id:
                    continue
                member.outfit_preset.CopyFrom(updated)
                if fashion is None:
                    fashion = entry.server_data.add(action_type=SceneActionType.SceneActionType_UPDATE_FASHION)
                changed = getattr(fashion.player.team, slot)
                changed.char_id = char_id
                changed.outfit_preset.CopyFrom(updated)
            for key, placed_id in placements.items():
                if placed_id == char_id:
                    furniture_id, seat_id = map(int, key.split(":"))
                    event = entry.server_data.add(
                        action_type=SceneActionType.SceneActionType_PLACED_CHARACTER_OUTFIT_UPDATE
                    )
                    event.character.character_id = char_id
                    event.character.furniture_id = furniture_id
                    event.character.seat_id = seat_id
                    event.character.outfit_preset.CopyFrom(updated)
        if entry.server_data:
            up_scene_action(session.scene_id, session.channel_id, notice)
