from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import GetLifeSkillReq, GetLifeSkillRsp, StatusCode

from utils import life_skill_store


@packet_handler(MsgId.GetLifeSkillReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = GetLifeSkillReq()
        req.ParseFromString(data)

        rsp = GetLifeSkillRsp()
        rsp.status = StatusCode.StatusCode_OK
        rsp.life_type = req.life_type
        life_skill_store.fill_skills(session.player_id, req.life_type, rsp.skill_info)
        session.send(MsgId.GetLifeSkillRsp, rsp, packet_id)  # 1395,1396
