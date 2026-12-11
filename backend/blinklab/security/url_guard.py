"""用户提交的模型 Base URL 安全校验（SSRF 防护）。

规则：
  - 空字符串合法，表示使用服务商默认地址
  - 只允许 http/https；生产环境（allow_private=False）强制 https
  - 禁止 URL 中内嵌用户名/密码
  - 生产环境拒绝回环、私网、链路本地、保留、组播、未指定地址
  - 保存时做 DNS 解析并校验全部解析结果；运行时可只做字面 IP 校验

说明：DNS 解析发生在保存阶段，运行阶段用 resolve=False 只校验字面 IP，
避免在事件循环里做阻塞 DNS；保存阶段已由 asyncio.to_thread 包裹。
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


class UnsafeURLError(ValueError):
    """Base URL 不安全，拒绝保存或使用。"""


_BLOCKED_ATTRS = (
    "is_private",
    "is_loopback",
    "is_link_local",
    "is_reserved",
    "is_multicast",
    "is_unspecified",
)


def _check_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_private: bool) -> None:
    if allow_private:
        return
    if any(getattr(ip, attr) for attr in _BLOCKED_ATTRS):
        raise UnsafeURLError(f"Base URL 指向内网或保留地址，已拒绝：{ip}")


def validate_base_url(
    url: str,
    allow_private: bool = False,
    resolve: bool = True,
) -> str:
    """校验并返回 Base URL。

    allow_private=True 用于本地开发（允许 http://localhost / 本地 Ollama）。
    """
    value = (url or "").strip()
    if not value:
        return ""

    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError("Base URL 只支持 http/https")
    if parsed.username or parsed.password:
        raise UnsafeURLError("Base URL 不允许包含用户名或密码")
    host = parsed.hostname
    if not host:
        raise UnsafeURLError("Base URL 缺少主机名")

    if not allow_private and parsed.scheme != "https":
        raise UnsafeURLError("生产环境 Base URL 必须使用 https")

    # 字面 IP：直接校验，无需 DNS
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        _check_ip(literal_ip, allow_private)
        return value

    if resolve:
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError as exc:
            raise UnsafeURLError("Base URL 端口不合法") from exc
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise UnsafeURLError(f"Base URL 主机名无法解析：{host}") from exc
        for info in infos:
            try:
                resolved_ip = ipaddress.ip_address(info[4][0])
            except ValueError:
                continue
            _check_ip(resolved_ip, allow_private)

    return value
