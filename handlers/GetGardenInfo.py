from handlers.GardenPlaceCharacter import replay_placements

from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from utils import furniture_capacity


@packet_handler(MsgId.GetGardenInfoReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        furniture_capacity.send_garden_info(session, packet_id)

        # 重放花园已放置角色

        replay_placements(session)
