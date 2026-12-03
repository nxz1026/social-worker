"""wechat-article-exporter 客户端：进程内共享 CookieJar + 串行锁。

exporter 的扫码登录是「会话式」的：先 POST /api/web/login/session/<sid> 拿
uuid cookie，再取二维码、轮询扫码状态，最后 bizlogin 换 auth-key。四步必须
落在同一个 cookie 会话里，所以这里用模块级 CookieJar 保存 cookie，并用
threading.Lock 把整段流程串行化（uvicorn 线程池会并发进来）。

只用标准库 urllib + http.cookiejar，不新增依赖。
"""
from __future__ import annotations

import http.cookiejar
import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:3100"
TIMEOUT = 10.0
LOGIN_TTL = 300.0          # 一次扫码会话超过 5 分钟视为放弃


class ExporterError(RuntimeError):
    """exporter 不可用或上游返回业务错误。"""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class _SecureOverHttp(http.cookiejar.DefaultCookiePolicy):
    """exporter 给 uuid / auth-key 都打了 Secure，但我们是 http://127.0.0.1。

    Python 默认策略不会把 Secure cookie 发回 http 请求，导致扫码会话断掉。
    这里只放开「回传」检查，其余域名/路径规则保持默认。
    """

    def return_ok_secure(self, cookie, request):  # noqa: N802 (stdlib 命名)
        return True


_JAR = http.cookiejar.CookieJar(_SecureOverHttp())
_LOCK = threading.RLock()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_JAR))
_login_started_at: float | None = None


def _url(base: str, path: str) -> str:
    return base.rstrip("/") + path


def _request(method: str, base: str, path: str, *,
             data: dict | None = None, timeout: float = TIMEOUT):
    """发请求，返回 (status, headers, body)。网络层失败统一抛 ExporterError。"""
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(_url(base, path), data=body, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise ExporterError(f"exporter 不可用：{exc}") from exc


def ping(base: str = DEFAULT_BASE, timeout: float = 1.5) -> bool:
    """exporter 首页是否 200。不碰共享 cookie，也不占锁。"""
    try:
        with urllib.request.urlopen(_url(base, "/"), timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _json(body: bytes) -> dict:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExporterError("exporter 返回无法解析") from exc
    return data if isinstance(data, dict) else {}


def _start_session(base: str) -> None:
    """新建扫码会话；exporter 通过 set-cookie 下发 uuid，由共享 jar 保存。"""
    global _login_started_at
    sid = f"{int(time.time() * 1000)}{random.randint(0, 99):02d}"
    status, _, body = _request("POST", base, f"/api/web/login/session/{sid}")
    data = _json(body)
    ret = (data.get("base_resp") or {}).get("ret")
    if status != 200 or ret != 0:
        msg = (data.get("base_resp") or {}).get("err_msg") or f"HTTP {status}"
        raise ExporterError(f"创建登录会话失败：{msg}")
    _login_started_at = time.time()


def qrcode(base: str = DEFAULT_BASE) -> bytes:
    """新建会话并取二维码 JPEG 字节。"""
    with _LOCK:
        _start_session(base)
        status, headers, body = _request(
            "GET", base, f"/api/web/login/getqrcode?rnd={int(time.time() * 1000)}")
        ctype = (headers.get("Content-Type") or "").lower()
        if status != 200 or not body or not body.startswith(b"\xff\xd8"):
            raise ExporterError(f"exporter 未返回二维码（HTTP {status}，{ctype or '无类型'}）")
        return body


def scan(base: str = DEFAULT_BASE) -> dict:
    """轮询扫码状态，原样返回 exporter 的 JSON。"""
    with _LOCK:
        status, _, body = _request("GET", base, "/api/web/login/scan")
        data = _json(body)
        if status != 200:
            raise ExporterError(f"查询扫码状态失败：HTTP {status}")
        return data


def _authkey_from_jar() -> str:
    for cookie in _JAR:
        if cookie.name == "auth-key" and cookie.value:
            return str(cookie.value)
    return ""


def bizlogin(base: str = DEFAULT_BASE) -> dict:
    """确认登录，返回 {authkey, nickname, avatar}。失败抛 ExporterError(400)。"""
    global _login_started_at
    payload = {
        "userlang": "zh_CN", "redirect_url": "", "cookie_forbidden": 0,
        "cookie_cleaned": 0, "plugin_used": 0, "login_type": 3, "token": "",
        "lang": "zh_CN", "f": "json", "ajax": 1,
    }
    with _LOCK:
        status, headers, body = _request(
            "POST", base, "/api/web/login/bizlogin?action=login", data=payload)
        data = _json(body)
        if data.get("err"):
            raise ExporterError(str(data["err"]), status=400)
        if status != 200:
            msg = (data.get("base_resp") or {}).get("err_msg") or f"HTTP {status}"
            raise ExporterError(f"登录失败：{msg}", status=400)
        authkey = _authkey_from_jar()
        if not authkey:
            # 兜底：直接从 Set-Cookie 头里取（jar 策略异常时仍能拿到）
            for raw in headers.get_all("Set-Cookie") or []:
                first = raw.split(";", 1)[0]
                if first.startswith("auth-key="):
                    authkey = first.split("=", 1)[1].strip()
                    break
        if not authkey:
            raise ExporterError("登录失败：exporter 未返回 auth-key", status=400)
        _login_started_at = None
        return {"authkey": authkey,
                "nickname": str(data.get("nickname") or ""),
                "avatar": str(data.get("avatar") or "")}


def logout() -> None:
    """清空共享 cookie 会话（authkey 文件由调用方删）。"""
    global _login_started_at
    with _LOCK:
        _JAR.clear()
        _login_started_at = None


def login_in_progress() -> bool:
    """是否有一个未完成的扫码会话（超过 5 分钟自动作废）。"""
    with _LOCK:
        if _login_started_at is None:
            return False
        if time.time() - _login_started_at > LOGIN_TTL:
            return False
        return True
