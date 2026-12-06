from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    CharacterStarUpReq,
    CharacterStarUpRsp,
    StatusCode,
    PackNotice,
    Character,
)

import utils.db as db
from utils import achieve_track, character_shards, item_mgr
from utils.res_loader import find_row


@packet_handler(MsgId.CharacterStarUpReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = CharacterStarUpReq()
        req.ParseFromString(data)
        rsp = CharacterStarUpRsp()
        character_data = db.get_characters(session.player_id, req.char_id)
        if not character_data:
            rsp.status = StatusCode.StatusCode_CharNotExist
            session.send(MsgId.CharacterStarUpRsp, rsp, packet_id)
            return

        character = Character.FromString(character_data[0])
        row = find_row("Character", "character_star", req.char_id)
        levels = row.get("star_info") if row else None
        if not isinstance(levels, (list, tuple)) or not levels:
            rsp.status = StatusCode.StatusCode_FAIL
            session.send(MsgId.CharacterStarUpRsp, rsp, packet_id)
            return

        notice = PackNotice(status=StatusCode.StatusCode_OK)
        if character_shards.is_full_star(character):
            converted = character_shards.convert_fragments(
                session.player_id, character, pack_notice=notice, rsp_items=rsp.items,
            )
            rsp.status = StatusCode.StatusCode_OK if converted else StatusCode.StatusCode_FAIL
            rsp.char_id = req.char_id
            rsp.star = character.star
            session.send(MsgId.CharacterStarUpRsp, rsp, packet_id)
            if notice.items:
                session.send(MsgId.PackNotice, notice, 0)
            return

        next_star = character.star + 1
        cost = next((level for level in levels
                     if isinstance(level, dict) and level.get("star") == next_star), None)
        item_id, item_num = (cost.get("item_i_d"), cost.get("item_num")) if cost else (None, None)
        if not isinstance(item_id, (int, str)) or not isinstance(item_num, (int, str)):
            rsp.status = StatusCode.StatusCode_FAIL
            session.send(MsgId.CharacterStarUpRsp, rsp, packet_id)
            return
        item_id, item_num = int(item_id), int(item_num)
        if item_id <= 0 or item_num <= 0:
            rsp.status = StatusCode.StatusCode_FAIL
            session.send(MsgId.CharacterStarUpRsp, rsp, packet_id)
            return
        if not item_mgr.consume_items(
            session.player_id, [(item_id, item_num)], pack_notice=notice,
        ):
            rsp.status = StatusCode.StatusCode_ITEM_NOT_ENOUGH
            session.send(MsgId.CharacterStarUpRsp, rsp, packet_id)
            return

        character.star = next_star
        db.set_character(session.player_id, req.char_id, character.SerializeToString())
        character_shards.convert_fragments(
            session.player_id, character, pack_notice=notice, rsp_items=rsp.items,
        )
        rsp.status = StatusCode.StatusCode_OK
        rsp.char_id = req.char_id
        rsp.star = character.star
        achieve_track.report(session, "star_up", match=character.star)
        session.send(MsgId.CharacterStarUpRsp, rsp, packet_id)
        session.send(MsgId.PackNotice, notice, 0)
