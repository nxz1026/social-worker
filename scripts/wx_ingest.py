#!/usr/bin/env python3
"""公众号 URL → inbox → 归档 → Cognee 入库（不需要微信登录态）。

复用 wx_news.process 完成抓取 + OCR + 摘要，再写 meta.json、调 scan-inbox.py
归档，最后 add/cognify 到「共享参考资料」数据集。
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import wx_news  # noqa: E402

DATASET = "共享参考资料"
DEFAULT_CATEGORY = "时事资讯"
CATEGORIES = ("时事资讯", "政策文件", "其他")
TIMEOUT = 180


class IngestError(Exception): pass          # 由 API 端点映射成不同状态码
class InvalidError(IngestError): pass
class BusyError(IngestError): pass
class DuplicateError(IngestError): pass
class FetchError(IngestError): pass
class ArchiveError(IngestError): pass


def valid_url(url: str) -> bool:
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    return u.scheme in ("http", "https") and (u.hostname or "").lower() == "mp.weixin.qq.com"


def _scalar(value: str) -> str:
    s = value.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
    return s


def _entries(root: Path) -> list[tuple[str, dict]]:
    """只解析台账 files.<token>.<field>，为一个 URL 判重不引入 YAML 依赖。"""
    try:
        text = (Path(root) / "state" / "manifest.yaml").read_text(encoding="utf-8")
    except OSError:
        return []
    out: list[tuple[str, dict]] = []
    cur: tuple[str, dict] | None = None
    for line in text.splitlines():
        m = re.match(r"^  ([^\s:][^:]*):\s*$", line)
        if m:
            if cur:
                out.append(cur)
            cur = (_scalar(m.group(1)), {})
        elif cur and (m := re.match(r"^    ([A-Za-z_][\w-]*):\s*(.*)$", line)):
            cur[1][m.group(1)] = _scalar(m.group(2))
    if cur:
        out.append(cur)
    return out


def _has_url(path: Path, url: str) -> bool:
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            return url in fh.read(32768)
    except OSError:
        return False


def _duplicate(root: Path, url: str) -> bool:
    for _, fields in _entries(root):
        if fields.get("url") == url:
            return True
        if fields.get("md") and _has_url(Path(root) / fields["md"], url):
            return True
    inbox = Path(root) / "inbox"
    for p in inbox.rglob("*") if inbox.is_dir() else ():
        if p.name.endswith(".meta.json"):
            try:
                if json.loads(p.read_text(encoding="utf-8")).get("url") == url:
                    return True
            except (OSError, ValueError, AttributeError):
                pass
        elif p.is_file() and p.suffix.lower() in {".md", ".txt"} and _has_url(p, url):
            return True
    return False


def _summary_model(root: Path) -> str:
    try:
        lines = (Path(root) / "config" / "wechat-news.yaml").read_text(
            encoding="utf-8").splitlines()
    except OSError:
        return "hy3"
    for line in lines:
        m = re.match(r"^\s*summary_model\s*:\s*([^#\n]+)", line)
        if m:
            return _scalar(m.group(1)) or "hy3"
    return "hy3"


@contextlib.contextmanager
def _lock(root: Path):
    state = Path(root) / "state"
    state.mkdir(parents=True, exist_ok=True)
    fd = os.open(state / ".kb-ingest.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BusyError("已有入库任务在处理") from exc
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _run(cmd: list[str], root: Path, timeout: int):
    env = os.environ.copy()
    env["SOCIAL_WORK_ROOT"] = str(root)
    return subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
                          timeout=timeout, env=env)


def _cognee(root: Path, scripts: Path, md_rel: str | None) -> str:
    md = Path(root) / md_rel if md_rel else None
    cognee = Path(scripts) / "cognee.py"
    if not md or not cognee.is_file() or not md.is_file():
        return "skip"
    try:
        if _run([sys.executable, str(cognee), "add", "--dataset", DATASET,
                 md_rel], root, TIMEOUT).returncode != 0:
            return "skip"
        ok = _run([sys.executable, str(cognee), "cognify", "--dataset", DATASET],
                  root, TIMEOUT).returncode == 0
        return "ok" if ok else "skip"
    except (OSError, subprocess.TimeoutExpired):
        return "skip"


def ingest(url: str, category: str = DEFAULT_CATEGORY, *, root, scripts) -> dict:
    url = str(url or "").strip()
    category = str(category or DEFAULT_CATEGORY).strip()
    if not valid_url(url):
        raise InvalidError("仅支持 http(s)://mp.weixin.qq.com/ 链接")
    if category not in CATEGORIES:
        raise InvalidError("category 只接受：" + "|".join(CATEGORIES))
    root, scripts = Path(root), Path(scripts)
    with _lock(root):
        if _duplicate(root, url):
            raise DuplicateError("该链接已入库")
        args = SimpleNamespace(max_images=20, no_summary=False,
                               summary_model=_summary_model(root), dry_run=False)
        try:
            result = wx_news.process(url, root / "inbox", args)
        except Exception as exc:  # noqa: BLE001 - 抓取/OCR/摘要统一按抓取失败
            raise FetchError(str(exc) or "抓取失败") from exc
        path = Path(str(result.get("file") or ""))
        if not path.is_file():
            raise FetchError("抓取未生成正文文件")
        path.with_name(path.name + ".meta.json").write_text(json.dumps(
            {"project": DATASET, "category": category, "url": url},
            ensure_ascii=False), encoding="utf-8")
        token = "local-" + hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        rel = path.relative_to(root / "inbox").as_posix()
        try:
            proc = _run([sys.executable, str(scripts / "scan-inbox.py"), "--only", rel,
                         "--no-pull", "--no-feishu", "--no-cognify"], root, TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            raise ArchiveError("归档超时（180 秒）") from exc
        except OSError as exc:
            raise ArchiveError(f"归档启动失败：{exc}") from exc
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "").strip()[-300:] or "无输出"
            raise ArchiveError(f"scan-inbox 返回 {proc.returncode}：{msg}")
        md_rel = next((f.get("md") for t, f in _entries(root) if t == token), None)
        return {"ok": True, "token": token, "title": result.get("title") or "",
                "url": url, "category": category,
                "ocr_chars": int(result.get("ocr_chars") or 0),
                "words": int(result.get("words") or 0),
                "cognee": _cognee(root, scripts, md_rel)}


