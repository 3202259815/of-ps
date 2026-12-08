from config import Config
from http_server.client_versions import resource_info


class DispatchHandler:
    @staticmethod
    def hot_update(params=None, host_header=None):
        resources = resource_info(params, host_header)
        return {
            "status": True, "message": "success",
            "hotOssUrl": resources["hotOssUrl"], "currentVersion": resources["currentVersion"],
            "server": resources["server"], "ssAppId": "c969ebf346794cc797ed6eb6c3eac089",
            "ssServerUrl": "https://te-of.inutan.com", "open_gm": True,
            "open_error_log": True, "open_netConnecting_log": True,
            "ipAddress": "127.0.0.1", "payUrl": "http://api-callback-of.inutan.com:19701",
            "isTestServer": True, "error_log_level": 2, "server_id": "10001", "open_cs": True,
        }

    @staticmethod
    def _echo_host(host_header=None):
        """监听 0.0.0.0 / 反代时用客户端访问 dispatch 的 Host 回填网关地址。

        否则客户端会拿到 0.0.0.0:25566 这种它自己连不上的地址。
        """
        configured = (getattr(Config, "GAME_SERVER_GADGET_IP", "") or "").strip()
        if configured and configured not in ("0.0.0.0", "::", "*"):
            return configured
        if not host_header:
            return configured or "127.0.0.1"
        host = host_header.strip()
        if host.startswith("["):  # [::1]:25565
            end = host.find("]")
            return host[1:end] if end > 0 else "127.0.0.1"
        return host.rsplit(":", 1)[0] if ":" in host else host

    @staticmethod
    def region_info(params=None, host_header=None):
        resources = resource_info(params)
        gate_ip = DispatchHandler._echo_host(host_header)
        return {
            "status": True, "message": "success",
            "gate_tcp_ip": gate_ip,
            "gate_tcp_port": Config.GAME_SERVER_GADGET_PORT,
            "is_server_open": True, "text": "",
            "client_log_tcp_ip": gate_ip,
            "client_log_tcp_port": Config.GAME_SERVER_GADGET_PORT,
            "currentVersion": resources["currentVersion"],
        }
