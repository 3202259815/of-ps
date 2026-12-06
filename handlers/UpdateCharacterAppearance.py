from config import Config
from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

import logging

from proto.net_pb2 import (
    Character,
    CharacterAppearance,
    UpdateCharacterAppearanceReq,
    UpdateCharacterAppearanceRsp,
    ServerSceneSyncDataNotice,
    SceneActionType,
    StatusCode,
)
import utils.db as db
from utils import achieve_track, character_tools
from utils.res_loader import find_row, res
from server.scene_data import up_scene_action
from utils.pb_create import update_scene_vehicle

logger = logging.getLogger(__name__)


"""
# 角色外观更新 1671 1672(本人通知 1674)
# - umbrella/badge 等字段按请求非默认值覆盖
# - 校验: 角色已拥有 / 雨伞在 Umbrella.umbrella 配置内
# - 场景外观通过携带 player_id 的 ServerSceneSyncDataNotice 同步
"""


@packet_handler(MsgId.UpdateCharacterAppearanceReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = UpdateCharacterAppearanceReq()
        req.ParseFromString(data)

        rsp = UpdateCharacterAppearanceRsp()
        rsp.status = StatusCode.StatusCode_OK
        rsp.char_id = req.char_id

        char_id = req.char_id
        chars = db.get_characters(session.player_id, char_id)

        # 雨伞须在 Umbrella.umbrella 配置内(0=无)
        _umbrellas = {
            u.get("item_i_d")
            for u in res.get("Umbrella", {}).get("umbrella", {}).get("datas", [])
            if isinstance(u, dict)
        }
        if (
            req.HasField("appearance")
            and req.appearance.umbrella_id
            and _umbrellas
            and req.appearance.umbrella_id not in _umbrellas
        ):
            rsp.status = StatusCode.StatusCode_CFG_NOT_FOUND
            session.send(MsgId.UpdateCharacterAppearanceRsp, rsp, packet_id)
            return

        if not chars:
            rsp.status = StatusCode.StatusCode_CharNotExist
            session.send(MsgId.UpdateCharacterAppearanceRsp, rsp, packet_id)
            return

        character = Character()
        character.ParseFromString(chars[0])
        tools = {}
        if req.HasField("appearance"):
            for kind, field in character_tools.TOOL_APPEARANCE_FIELDS.items():
                value = getattr(req.appearance, field)
                if not value:
                    continue
                tool = character_tools.find_tool(session.player_id, value)
                row = find_row("Weapon", "weapon", tool.weapon_id) if tool else None
                if row is None or row.get("new_weapon_type") != kind:
                    rsp.status = StatusCode.StatusCode_ITEM_NOT_ENOUGH
                    session.send(MsgId.UpdateCharacterAppearanceRsp, rsp, packet_id)
                    return
                setattr(req.appearance, field, tool.instance_id)
                tools[kind] = tool

        # 请求和通知均为槽位增量；完整外观只保存在角色及场景状态中。
        changed = CharacterAppearance()
        if req.HasField("appearance"):
            appearance = req.appearance
            default_appearance = CharacterAppearance()
            for field_name in Config.UPDATE_CHARACTER_APPEARANCE_FIELDS:
                value = getattr(appearance, field_name)
                if (value != getattr(default_appearance, field_name)
                        and value != getattr(character.character_appearance, field_name)):
                    setattr(
                        character.character_appearance,
                        field_name,
                        value,
                    )
                    setattr(changed, field_name, value)

        # 即使服务端槽位已是目标值，也回传选择结果供客户端恢复本地状态。
        rsp.appearance.CopyFrom(req.appearance)
        if req.appearance.shovel_instance_id:
            # 客户端漏掉 shovel 的刷新检查，且每个旧槽位都会单独发出
            # 刷新/成功提示。请求未携带旧槽位时只补一个已有值，避免重复提示。
            refresh_fields = [
                field for field in Config.UPDATE_CHARACTER_APPEARANCE_FIELDS
                if field != "shovel_instance_id"
            ]
            if not any(getattr(rsp.appearance, field) for field in refresh_fields):
                # 优先雨伞，避免徽章还会触发额外的队长徽章刷新。
                for field in ("umbrella_id", *refresh_fields):
                    value = getattr(character.character_appearance, field)
                    if value:
                        setattr(rsp.appearance, field, value)
                        break
        if not changed.ListFields():
            session.send(MsgId.UpdateCharacterAppearanceRsp, rsp, packet_id)
            return

        active_id = character_tools.scene_tool_id(session.player_id, character.gather_weapon)
        active = find_row("Weapon", "weapon", active_id) if active_id else None
        replacement = tools.get(active.get("new_weapon_type")) if active else None
        if replacement is not None:
            character.gather_weapon = replacement.instance_id

        db.set_character(session.player_id, char_id, character.SerializeToString())

        # 成就: 前往时装-更换雨伞(param=2 雨伞位)
        if changed.umbrella_id:
            achieve_track.report(session, "change_umbrella", match=2)
        # 成就: 修改队长外观1次(壁纸/勋章等, 仅队长)
        if achieve_track.captain_id(session.player_id) == char_id:
            achieve_track.report(session, "appearance_change")

        # 如果更换的是badge且是队伍1号位, 同步队长徽章列
        if (
            changed.badge
            and achieve_track.captain_id(session.player_id) == char_id
        ):
            db.set_players_info(
                session.player_id, "team_leader_badge", req.appearance.badge
            )
            session.badge_id = req.appearance.badge

        session.send(MsgId.UpdateCharacterAppearanceRsp, rsp, packet_id)

        # CharacterAppearanceUpdateNotice 会修改客户端的所有角色；
        # 角色装扮仅通过带 char_id 的回包及下方的场景队伍增量同步。

        # 只更新当前场景队伍中对应角色的外观，保留位置和副本队伍状态。
        team = session.scene_player.team
        scene_characters = [
            member for member in (team.char1, team.char2, team.char3)
            if member.char_id == char_id
        ]
        if not scene_characters:
            return
        for member in scene_characters:
            member.character_appearance.CopyFrom(character.character_appearance)
            member.gather_weapon = character_tools.scene_tool_id(session.player_id, character.gather_weapon)
        notice = ServerSceneSyncDataNotice(status=StatusCode.StatusCode_OK)
        entry = notice.data.add(player_id=session.player_id)
        change = entry.server_data.add(
            action_type=SceneActionType.SceneActionType_UPDATE_APPEARANCE
        )
        change.player.player_id = session.player_id
        for slot in ("char1", "char2", "char3"):
            if getattr(team, slot).char_id == char_id:
                member = getattr(change.player.team, slot)
                member.char_id = char_id
                member.character_appearance.CopyFrom(changed)
        if replacement is not None:
            # UPDATE_APPEARANCE 只刷新装扮槽位；手持工具模型由 UPDATE_EQUIP 更新。
            update_scene_vehicle(session)
            equip = entry.server_data.add(action_type=SceneActionType.SceneActionType_UPDATE_EQUIP)
            equip.player.CopyFrom(session.scene_player)
        up_scene_action(session.scene_id, session.channel_id, notice)
