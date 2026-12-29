"""Outbound URL SSRF guard & bounded HTTP reader."""
from __future__ import annotations

import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

MAX_HTTP_BODY_BYTES = 10 * 1024 * 1024  # 10 MiB


class UnsafeUrlError(ValueError):
    """Raised when an outbound URL violates protocol or network policy."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            "已禁止外部模型接口重定向",
            headers,
            fp,
        )


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_local: bool) -> bool:
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return True
    if not allow_local and (ip.is_loopback or ip.is_private):
        return True
    return False


def validate_outbound_url(raw_url: str, *, allow_local: bool = False) -> str:
    """Validate an outbound HTTP(S) URL against SSRF & dangerous schemes.

    - Always rejects non-http(s) schemes (file://, ftp://, etc.), embedded credentials,
      link-local (169.254.0.0/16, fe80::/10), multicast, unspecified, and reserved IPs.
    - When ``allow_local=False``, also rejects loopback & RFC1918/ULA private IPs.
    """
    url = str(raw_url or "").strip()
    if not url:
        raise UnsafeUrlError("接口地址不能为空")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise UnsafeUrlError("接口地址仅支持 http:// 或 https:// 协议")
    if parsed.username or parsed.password:
        raise UnsafeUrlError("接口地址不允许包含账号密码信息")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise UnsafeUrlError("接口地址缺少主机名")
    if not allow_local and host in ("localhost", "localhost.localdomain"):
        raise UnsafeUrlError("不允许使用本机回环地址作为外部接口地址")

    # Direct IP literal check first
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if _is_forbidden_ip(ip_obj, allow_local=allow_local):
            raise UnsafeUrlError("不允许访问内网、回环或保留 IP 地址")
        return url

    # Resolve DNS when checking non-local or link-local metadata hosts
    if not allow_local:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise UnsafeUrlError(f"无法解析接口域名：{host}") from exc
        if not infos:
            raise UnsafeUrlError(f"接口域名无可用解析记录：{host}")
        for info in infos:
            addr = info[4][0]
            try:
                resolved_ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if _is_forbidden_ip(resolved_ip, allow_local=False):
                raise UnsafeUrlError("接口域名解析到受禁止的内网或保留地址")
    return url


def safe_urlopen(
    req: urllib.request.Request,
    *,
    timeout: int | float = 60,
    allow_local: bool = False,
) -> Any:
    """Validate request URL and open without following redirects."""
    validate_outbound_url(req.full_url, allow_local=allow_local)
    opener = urllib.request.build_opener(_NoRedirectHandler())
    return opener.open(req, timeout=timeout)


def read_response_bounded(resp: Any, max_bytes: int = MAX_HTTP_BODY_BYTES) -> bytes:
    """Read HTTP response bytes up to ``max_bytes`` to avoid OOM."""
    data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"上游响应体超过上限（{max_bytes} 字节）")
    return data
