"""飞书/Lark Bot 统一在线告警模块（复用 scripts/notify.py）。

特性：
1. 异步非阻塞：守护线程发送，绝不拖慢 API 主请求；
2. 冷却去重（Cooldown）：同类 alert_key 在冷却窗口内（默认 10 分钟）只发 1 条，
   下次发送时附带期间被抑制的次数，防止上游抖动刷屏；
3. 测试环境静默：检测到 PYTEST_CURRENT_TEST 或 SOCIALWORK_ALERT_ENABLED=0 自动跳过。
"""
from __future__ import annotations

import importlib.util
import logging
import os
import threading
import time
from pathlib import Path

_log = logging.getLogger("social-work.alert")
_LOCK = threading.Lock()
_LAST_SENT: dict[str, float] = {}
_SUPPRESSED: dict[str, int] = {}
_DEFAULT_COOLDOWN = int(os.environ.get("SOCIALWORK_ALERT_COOLDOWN", "600") or "600")

_LEVEL_ICON = {
    "critical": "🚨",
    "error": "❌",
    "warn": "⚠️",
    "info": "ℹ️",
}


def _enabled() -> bool:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    flag = (os.environ.get("SOCIALWORK_ALERT_ENABLED") or "1").strip().lower()
    return flag not in ("0", "false", "no", "off")


def _notify_send(text: str, root: Path) -> bool:
    script = root / "scripts" / "notify.py"
    if not script.is_file():
        script = Path(__file__).resolve().parents[1] / "scripts" / "notify.py"
    if not script.is_file():
        _log.warning("alert: 找不到 scripts/notify.py，跳过发送")
        return False
    try:
        spec = importlib.util.spec_from_file_location("_sw_notify_mod", script)
        if spec is None or spec.loader is None:
            return False
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return bool(mod.send(text, root, as_identity="bot", timeout=20))
    except Exception as exc:
        _log.warning("alert: 发送飞书告警异常：%s", exc)
        return False


def emit_alert(
    key: str,
    title: str,
    detail: str = "",
    *,
    level: str = "warn",
    cooldown: int | None = None,
    root: Path | None = None,
) -> bool:
    """异步发送飞书告警（带按 key 冷却去重）。返回 True 表示已提交发送，False 表示被静默或冷却抑制。"""
    if not _enabled():
        return False

    cd = _DEFAULT_COOLDOWN if cooldown is None else max(0, int(cooldown))
    now = time.time()
    suppressed = 0
    with _LOCK:
        last = _LAST_SENT.get(key, 0.0)
        if cd > 0 and (now - last) < cd:
            _SUPPRESSED[key] = _SUPPRESSED.get(key, 0) + 1
            return False
        suppressed = _SUPPRESSED.pop(key, 0)
        _LAST_SENT[key] = now

    icon = _LEVEL_ICON.get(level, "⚠️")
    lines = [f"{icon} [social-worker] {title}"]
    if detail:
        lines.append(str(detail).strip()[:800])
    if suppressed > 0:
        lines.append(f"（此前冷却期内已合并同类告警 {suppressed} 次）")
    msg = "\n".join(lines)
    base_root = Path(root) if root else Path(os.environ.get("SOCIAL_WORK_ROOT") or "/srv/social-work")

    def _bg():
        _notify_send(msg, base_root)

    t = threading.Thread(target=_bg, name=f"sw-alert-{key[:16]}", daemon=True)
    t.start()
    return True
