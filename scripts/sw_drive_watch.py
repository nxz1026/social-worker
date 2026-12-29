#!/usr/bin/env python3
"""Google Drive 备份 token 看门狗。

为什么需要：OAuth client 停在「测试」状态 ⇒ refresh token 7 天过期。
等备份失败才发现已经晚了一晚，这里提前发现 + 提前预警。

判据（不靠猜）：直接拿 refresh_token 打 Google token endpoint。
  - 200                     → 通道正常
  - invalid_grant           → refresh token 已死，必须重新授权
  - 其它/网络错误            → 单独分类，不误报成"授权失效"

去重：状态存 state/drive_watch.json，同一类告警不重复刷屏；恢复后补一条恢复通知。

用法：
  python3 scripts/sw_drive_watch.py            # 正常巡检
  python3 scripts/sw_drive_watch.py --dry-run  # 只打印将发的消息，不发送
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(os.environ.get("SOCIAL_WORK_ROOT", "/srv/social-work"))
CONF = Path.home() / ".config/rclone/rclone.conf"
STATE = ROOT / "state/drive_watch.json"
REMOTE = "shegong-drive"
CN = ZoneInfo("Asia/Shanghai")   # 系统时区是 UTC，告警文案统一按北京时间显示

TOKEN_TTL = dt.timedelta(days=7)   # Google 对 testing 应用的 refresh token 有效期
WARN48 = dt.timedelta(hours=48)    # 提前 48h 第一次提醒
WARN24 = dt.timedelta(hours=24)    # 提前 24h 再提醒一次
REPEAT = dt.timedelta(hours=6)     # 已失效后每 6h 重复一次

SSH_HOST = os.environ.get("SW_DRIVE_SSH_HOST", "<host>")
DRIVE_ACCOUNT = os.environ.get("SW_DRIVE_ACCOUNT", "<google-account>")
FIX = f"""修复（在服务器上操作，Windows 不用装 rclone）：
1) 建 SSH 隧道：ssh -N -L 53682:127.0.0.1:53682 ubuntu@{SSH_HOST}
2) 在服务器起授权并打开 http://127.0.0.1:53682/auth?state=...
3) 浏览器登录 {DRIVE_ACCOUNT} 并同意授权
4) 写回 rclone.conf + 自检 + 补备份"""


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def cn(t: dt.datetime) -> str:
    return t.astimezone(CN).strftime("%m-%d %H:%M CST")


def parse(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    return dt.datetime.fromisoformat(ts)


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(st: dict) -> None:
    import os
    import tempfile

    STATE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".drive-watch-", suffix=".json.tmp", dir=str(STATE.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(st, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_name, STATE)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def read_conf() -> tuple[str, str, str]:
    """返回 (client_id, client_secret, refresh_token)。"""
    text = CONF.read_text(encoding="utf-8")
    sec = re.search(r"^\[shegong-drive\](.*?)(?=^\[|\Z)", text, re.S | re.M)
    if not sec:
        raise RuntimeError("rclone.conf 中缺少 [shegong-drive] 配置段")
    body = sec.group(1)
    m_cid = re.search(r"^client_id\s*=\s*(\S+)", body, re.M)
    m_csec = re.search(r"^client_secret\s*=\s*(\S+)", body, re.M)
    m_tok = re.search(r"^token\s*=\s*(\{.*\})", body, re.M)
    if not (m_cid and m_csec and m_tok):
        raise RuntimeError("[shegong-drive] 段缺少 client_id / client_secret / token")
    return m_cid.group(1), m_csec.group(1), json.loads(m_tok.group(1))["refresh_token"]


def probe(cid: str, csec: str, rt: str) -> tuple[str, str]:
    """打一次 refresh，返回 (状态, 细节)。状态：ok / invalid_grant / network。"""
    data = urllib.parse.urlencode({
        "client_id": cid, "client_secret": csec,
        "refresh_token": rt, "grant_type": "refresh_token",
    }).encode()
    try:
        with urllib.request.urlopen(
            urllib.request.Request("https://oauth2.googleapis.com/token", data=data),
            timeout=20,
        ) as r:
            json.loads(r.read())
            return "ok", ""
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if "invalid_grant" in body:
            return "invalid_grant", body[:160]
        return "network", f"HTTP {e.code} {body[:120]}"
    except Exception as e:  # 超时/DNS/连接失败都归到网络
        return "network", str(e)[:160]


def send(text: str, dry: bool) -> bool:
    if dry:
        print("=== 将发送 ===\n" + text)
        return True
    sys.path.insert(0, str(ROOT / "scripts"))
    import notify
    if not notify.send(text, ROOT, as_identity="bot"):
        print("watch: 飞书发送失败（见 stderr）", file=sys.stderr)
        return False
    return True


def main() -> int:
    import hashlib

    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    st = load_state()
    cid, csec, rt = read_conf()
    key = hashlib.sha256(rt.encode("utf-8")).hexdigest()[:24]

    t = now()
    if st.get("refresh_key") != key:
        st = {
            "refresh_key": key,
            "first_seen": iso(t),
            "expected_expiry": iso(t + TOKEN_TTL),
            "alerted_warn48": None,
            "alerted_warn24": None,
            "alerted_expired": None,
            "alerted_network": None,
            "last_status": "unknown",
        }

    status, detail = probe(cid, csec, rt)
    exp = parse(st["expected_expiry"]) or (t + TOKEN_TTL)
    left = exp - t
    notify_failed = False

    if status == "ok":
        if st.get("last_status") in ("invalid_grant", "network"):
            if not send(f"✅ Google Drive 备份授权已恢复（{cn(t)}）\n"
                        f"refresh token 重新可用，今晚 22:00 备份可正常跑。", a.dry_run):
                notify_failed = True
        if left <= WARN24 and not st.get("alerted_warn24"):
            if send(f"⚠️ Google Drive 备份授权预计 {cn(exp)} 前后失效"
                    f"（剩余 {int(left.total_seconds() // 3600)} 小时）。\n" + FIX, a.dry_run):
                st["alerted_warn24"] = iso(t)
            else:
                notify_failed = True
        elif left <= WARN48 and not st.get("alerted_warn48"):
            if send(f"⚠️ Google Drive 备份授权预计 {cn(exp)} 前后失效"
                    f"（剩余 {int(left.total_seconds() // 3600)} 小时），请提前安排重新授权。\n" + FIX, a.dry_run):
                st["alerted_warn48"] = iso(t)
            else:
                notify_failed = True
    elif status == "invalid_grant":
        last = parse(st.get("alerted_expired"))
        if not last or t - last >= REPEAT:
            if send(f"❌ Google Drive 备份授权已失效（{cn(t)}）\n"
                    f"refresh token 被 Google 拒绝：{detail}\n"
                    f"今晚 22:00 的 social-work-nightly 备份会失败。\n" + FIX, a.dry_run):
                st["alerted_expired"] = iso(t)
            else:
                notify_failed = True
    else:  # network
        last = parse(st.get("alerted_network"))
        if not last or t - last >= REPEAT * 2:
            if send(f"⚠️ Google Drive 连通性异常（非授权问题，{cn(t)}）\n{detail}\n"
                    f"若持续，检查服务器出网。", a.dry_run):
                st["alerted_network"] = iso(t)
            else:
                notify_failed = True

    st["last_status"] = status
    st["last_checked"] = iso(t)
    save_state(st)
    print(f"{iso(t)} status={status} left={int(left.total_seconds() // 3600)}h "
          f"exp={cn(exp)}")
    return 1 if notify_failed else 0


if __name__ == "__main__":
    sys.exit(main())
