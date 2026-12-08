"""按客户端包版本及平台选择资源版本，两个 dispatch 接口共用。"""

from functools import lru_cache
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlparse

from fastapi import HTTPException, Request
from config import Config

_VERSION = re.compile(r"\d{4}(?:-\d{2}){5}(?:_\d{4}(?:-\d{2}){5})?\Z")


@lru_cache(maxsize=8)
def _load(path):
    with Path(path).open(encoding="utf-8") as source:
        data = json.load(source)
    if not isinstance(data, dict):
        raise TypeError("client version configuration must be an object")
    return data


async def request_params(request: Request, *, strip_values=True):
    params = dict(request.query_params)
    body = await request.body()
    if body:
        content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
        if content_type == "application/json":
            try:
                payload = json.loads(body)
            except (ValueError, UnicodeDecodeError) as error:
                raise HTTPException(status_code=400, detail="Invalid JSON body") from error
            if not isinstance(payload, dict):
                raise HTTPException(status_code=400, detail="Expected a JSON object")
            params.update(payload)
        elif content_type == "multipart/form-data":
            params.update(await request.form())
        else:
            params.update(parse_qsl(body.decode("utf-8"), keep_blank_values=True))
    return {str(key).lower(): str(value).strip() if strip_values else str(value) for key, value in params.items()
            if isinstance(value, (str, int))}


_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "0.0.0.0", "::1")


def _host_of(url):
    try:
        return (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def _host_part(host_header):
    """`dsp-prod-of.inutan.com:18881` / `[::1]:18881` -> 主机名。"""
    host = (host_header or "").strip()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end > 0 else ""
    return host.rsplit(":", 1)[0] if ":" in host else host


def _public_cdn(url, host_header=None):
    """配置里写的是本机地址时替换成对外地址。

    本地调试时 client_versions.json 里存的是 http://127.0.0.1:21000/Resources，
    这个值一旦被带到公网服务器，客户端会去连它自己的 127.0.0.1，表现为
    「配置信息获取失败」。所以下发前按优先级换掉：
    RES_URL（公网）> PUBLIC_IP > 客户端访问 dispatch 时的 Host。
    """
    host = _host_of(url)
    if host and host not in _LOOPBACK_HOSTS:
        return url

    port = getattr(Config, "HTTP_PORT", 25565)

    res_url = (getattr(Config, "RES_URL", "") or "").strip()
    if res_url and _host_of(res_url) not in _LOOPBACK_HOSTS:
        return res_url.rstrip("/")

    public_ip = (getattr(Config, "GAME_SERVER_GADGET_IP", "") or "").strip()
    if public_ip and public_ip not in _LOOPBACK_HOSTS + ("::", "*"):
        return "http://%s:%s/Resources" % (public_ip, port)

    # 最后兜底：用客户端访问 dispatch 时用的域名（反向代理场景常见）
    echo = _host_part(host_header)
    if echo and echo.lower() not in _LOOPBACK_HOSTS:
        return "http://%s:%s/Resources" % (echo, port)
    return url


def resource_info(params=None, host_header=None):
    params = params or {}
    data = _load(str(Config.CLIENT_VERSIONS_PATH))
    platform = params.get("os", "").lower()
    account_type = params.get("accounttype", "").lower()
    version = params.get("version", "")
    if version and not _VERSION.fullmatch(version):
        raise HTTPException(status_code=400, detail="Invalid client resource version")
    base = version.split("_", 1)[0]
    platforms = data.get("Platforms", {})
    platform_versions = platforms.get(platform, {}) if isinstance(platforms, dict) else {}
    profile = platform_versions.get(account_type, platform_versions.get("*", {})) if isinstance(platform_versions, dict) else {}
    profile = profile if isinstance(profile, dict) else {}
    versions = profile.get("VersionMap", {})
    selected = versions.get(base) if isinstance(versions, dict) else None
    if selected is None:
        versions = data.get("VersionMap", {})
        selected = versions.get(base) if isinstance(versions, dict) else None
    if selected is None:
        selected = profile.get("currentVersion", data.get("currentVersion"))
    if not isinstance(selected, str) or not _VERSION.fullmatch(selected):
        raise HTTPException(status_code=400, detail="Invalid client resource version")
    return {
        "currentVersion": selected,
        "hotOssUrl": _public_cdn(profile.get("hotOssUrl") or Config.RES_URL, host_header),
        "server": profile.get("server", "cn_prod_main"),
    }
