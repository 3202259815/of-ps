from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

import utils.db as db
from proto.net_pb2 import OtherPlayerInfoReq, OtherPlayerInfoRsp, FriendStatus, StatusCode
from utils.pb_create import make_PlayerBriefInfo


@packet_handler(MsgId.OtherPlayerInfoReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = OtherPlayerInfoReq()
        req.ParseFromString(data)

        rsp = OtherPlayerInfoRsp()
        rsp.status = StatusCode.StatusCode_OK
        player_id = req.player_id
        if not db.get_players_info(player_id, "player_id"):
            # 玩家不存在
            rsp.status = StatusCode.StatusCode_PLAYER_NOT_FOUND
            session.send(MsgId.OtherPlayerInfoRsp, rsp, packet_id)
            return

        make_PlayerBriefInfo(player_id, rsp.other_info)

        friend_info = db.get_friend_info(
            session.player_id,
            player_id,
            "friend_status,alias,friend_tag,friend_intimacy,friend_background",
        )
        if len(friend_info) == 5 and friend_info[0] is not None:
            (
                friend_status, alias, friend_tag, friend_intimacy, friend_background,
            ) = friend_info
            rsp.friend_status = friend_status
            rsp.alias = alias if alias is not None else ""
            rsp.friend_tag = friend_tag if friend_tag is not None else 0
            rsp.friend_intimacy = friend_intimacy if friend_intimacy is not None else 0
            rsp.friend_background = friend_background if friend_background is not None else 0
        if (
            db.get_friend_info(player_id, session.player_id, "friend_status")[0]
            == FriendStatus.FriendStatus_BLACK
        ):
            # 任意一方黑名单都导致双方不可加好友
            rsp.friend_status = FriendStatus.FriendStatus_BLACK
        if player_id == session.player_id:
            rsp.friend_status = FriendStatus.FriendStatus_FRIEND
        session.send(MsgId.OtherPlayerInfoRsp, rsp, packet_id)
