from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import GetMailsRsp, StatusCode

import logging

from utils import boss_rush_state, character_birthday, db

logger = logging.getLogger(__name__)


@packet_handler(MsgId.GetMailsReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        character_birthday.for_player(session)
        boss_rush_state.settle_pending_rewards(session)
        rsp = GetMailsRsp()
        rsp.status = StatusCode.StatusCode_OK

        for mail in db.get_mail(session.player_id):
            rsp.mails.add().ParseFromString(mail)

        logger.info("[GetMails] player=%s mails=%d", session.player_id, len(rsp.mails))
        session.send(MsgId.GetMailsRsp, rsp, packet_id)  # 1121,1122
