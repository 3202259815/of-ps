from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    CharacterGatherWeaponUpdateReq,
    CharacterGatherWeaponUpdateRsp,
    StatusCode,
    Character,
    ServerSceneSyncDataNotice,
    SceneActionType,
)

import utils.db as db
from utils import character_tools
from utils.res_loader import find_row
from utils.pb_create import update_scene_vehicle
from server.scene_data import up_scene_action


@packet_handler(MsgId.CharacterGatherWeaponUpdateReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = CharacterGatherWeaponUpdateReq()
        req.ParseFromString(data)

        character_id = req.character_id
        weapon_id = req.weapon_id

        character_data = db.get_characters(session.player_id, character_id)
        if not character_data:
            rsp = CharacterGatherWeaponUpdateRsp()
            rsp.status = StatusCode.StatusCode_FAIL
            session.send(MsgId.CharacterGatherWeaponUpdateRsp, rsp, packet_id)
            return

        character = Character()
        character.ParseFromString(character_data[0])
        tool = character_tools.find_tool(session.player_id, weapon_id) if weapon_id else None
        if weapon_id and tool is None:
            rsp = CharacterGatherWeaponUpdateRsp(status=StatusCode.StatusCode_ITEM_NOT_ENOUGH)
            session.send(MsgId.CharacterGatherWeaponUpdateRsp, rsp, packet_id)
            return
        if tool is not None:
            row = find_row("Weapon", "weapon", tool.weapon_id)
            field = character_tools.TOOL_APPEARANCE_FIELDS.get(row.get("new_weapon_type"))
            if field:
                setattr(character.character_appearance, field, tool.instance_id)
        character.gather_weapon = tool.instance_id if tool is not None else 0
        scene_weapon_id = tool.weapon_id if tool is not None else 0

        db.set_character(session.player_id, character_id, character.SerializeToString())

        # 场景同步
        members = [
            member for member in (session.scene_player.team.char1, session.scene_player.team.char2, session.scene_player.team.char3)
            if member.char_id == character_id
        ]
        if members:
            for member in members:
                member.gather_weapon = scene_weapon_id
                member.character_appearance.CopyFrom(character.character_appearance)
            update_scene_vehicle(session)

            sy = ServerSceneSyncDataNotice()
            sy.status = StatusCode.StatusCode_OK

            data = sy.data.add()
            data.player_id = session.player_id
            tmp = data.server_data.add()
            tmp.action_type = (
                SceneActionType.SceneActionType_UPDATE_EQUIP
            )  # 使用装备更新枚举
            tmp.player.CopyFrom(session.scene_player)

            up_scene_action(session.scene_id, session.channel_id, sy)

        rsp = CharacterGatherWeaponUpdateRsp()
        rsp.status = StatusCode.StatusCode_OK

        session.send(
            MsgId.CharacterGatherWeaponUpdateRsp, rsp, packet_id
        )  # 1955 1956 采集武器更新
