#!/usr/bin/env python3
"""外部工具推送的「标题+正文+原文链接」→ inbox → 归档 → Cognee（只用标准库）。"""
from __future__ import annotations
import contextlib, fcntl, hashlib, json, os, re, subprocess, sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
DATASET = "共享参考资料"
DEFAULT_CATEGORY = "时事资讯"
CATEGORIES = ("时事资讯", "政策文件", "其他")
MIN_CHARS, MAX_CHARS, TIMEOUT = 10, 60000, 180
_BAD_NAME = re.compile(r'[\\/:*?"<>|\n\r\t]')
_DATE_SUFFIX = re.compile(r"-\d{8}$")
class IngestError(Exception): pass
class InvalidError(IngestError): pass
class DuplicateError(IngestError): pass
class ArchiveError(IngestError): pass
def valid_url(url: str) -> bool:
    try: u = urlsplit(url)
    except ValueError: return False
    return u.scheme in ("http", "https") and (u.hostname or "").lower() == "mp.weixin.qq.com"
def _entries(root: Path) -> list[tuple[str, dict]]:
    """只解析台账 files.<token>.<field>，不引入 YAML 依赖。"""
    try: text = (Path(root) / "state" / "manifest.yaml").read_text(encoding="utf-8")
    except OSError: return []
    out: list[tuple[str, dict]] = []
    cur: tuple[str, dict] | None = None
    for line in text.splitlines():
        if m := re.match(r"^  ([^\s:][^:]*):\s*$", line):
            if cur: out.append(cur)
            cur = (m.group(1).strip().strip("\"'"), {})
        elif cur and (m := re.match(r"^    ([A-Za-z_][\w-]*):\s*(.*)$", line)):
            cur[1][m.group(1)] = m.group(2).strip().strip("\"'")
    if cur: out.append(cur)
    return out
def _has_url(path: Path, url: str) -> bool:
    try:
        return url in path.read_text(encoding="utf-8", errors="ignore")[:32768]
    except OSError: return False
def _duplicate(root: Path, url: str | None, title: str) -> bool:
    for _, f in _entries(root):
        if url:
            if f.get("url") == url or (f.get("md") and _has_url(Path(root) / f["md"], url)):
                return True
        else:
            name = str(f.get("name") or "") or Path(str(f.get("original") or "")).name
            if _DATE_SUFFIX.sub("", Path(name).stem) == title:
                return True
    if not url: return False
    inbox = Path(root) / "inbox"
    for p in inbox.rglob("*") if inbox.is_dir() else ():
        if p.name.endswith(".meta.json"):
            try:
                if json.loads(p.read_text(encoding="utf-8")).get("url") == url:
                    return True
            except (OSError, ValueError, AttributeError): pass
        elif p.is_file() and p.suffix.lower() in {".md", ".txt"} and _has_url(p, url):
            return True
    return False
def _run(cmd: list[str], root: Path):
    return subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
        timeout=TIMEOUT, env={**os.environ, "SOCIAL_WORK_ROOT": str(root)})

def _cognee(root: Path, scripts: Path, md_rel: str | None) -> str:
    md = Path(root) / md_rel if md_rel else None
    cognee = Path(scripts) / "cognee.py"
    if not md or not cognee.is_file() or not md.is_file(): return "skip"
    try:
        if _run([sys.executable, str(cognee), "add", "--dataset", DATASET,
                 md_rel], root).returncode != 0: return "skip"
        return "ok" if _run([sys.executable, str(cognee), "cognify",
                             "--dataset", DATASET], root).returncode == 0 else "skip"
    except (OSError, subprocess.TimeoutExpired): return "skip"

def ingest(payload: dict, *, root, scripts) -> dict:
    data = payload if isinstance(payload, dict) else {}
    title = str(data.get("title") or "").strip()
    content = str(data.get("content") or "").strip()
    url = str(data.get("source_url") or "").strip() or None
    account = str(data.get("account") or "").strip() or None
    pub = str(data.get("publish_date") or "").strip() or None
    category = str(data.get("category") or DEFAULT_CATEGORY).strip()
    if not title: raise InvalidError("title 不能为空")
    if not MIN_CHARS <= len(content) <= MAX_CHARS:
        raise InvalidError(f"content 长度需在 {MIN_CHARS}~{MAX_CHARS} 字之间")
    if url and not valid_url(url):
        raise InvalidError("source_url 仅支持 http(s)://mp.weixin.qq.com/ 链接")
    if category not in CATEGORIES:
        raise InvalidError("category 只接受：" + "|".join(CATEGORIES))
    if pub:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", pub): raise ValueError
            datetime.strptime(pub, "%Y-%m-%d")
        except ValueError as exc:
            raise InvalidError("publish_date 格式应为 YYYY-MM-DD") from exc
    root, scripts = Path(root), Path(scripts)
    # 文本入库独立锁：与 .kb-ingest.lock 分开，两者可并行。
    state = root / "state"
    state.mkdir(parents=True, exist_ok=True)
    fd = os.open(state / ".kb-text-ingest.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if _duplicate(root, url, title):
            raise DuplicateError("该链接已入库" if url else "同名文章已入库")
        safe = (_BAD_NAME.sub("-", title).strip() or "untitled")[:60]
        day = (pub or datetime.now().strftime("%Y-%m-%d")).replace("-", "")
        path = root / "inbox" / f"{safe}-{day}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        if url: lines.append(f"> 原文：[{title}]({url})")
        if account:
            lines.append(f"> 公众号：{account}" + (f"　发布：{pub}" if pub else ""))
        elif pub: lines.append(f"> 发布：{pub}")
        lines += ["", "## 正文", "", content, ""]
        data = "\n".join(lines)
        path.write_text(data, encoding="utf-8")
        meta = {"project": DATASET, "category": category}
        for key, value in (("url", url), ("source", "workbuddy"),
                           ("account", account), ("publish_date", pub)):
            if value: meta[key] = value
        path.with_name(path.name + ".meta.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        rel = path.relative_to(root / "inbox").as_posix()
        try:
            proc = _run([sys.executable, str(scripts / "scan-inbox.py"), "--only", rel,
                         "--no-pull", "--no-feishu", "--no-cognify"], root)
        except subprocess.TimeoutExpired as exc:
            raise ArchiveError("归档超时（180 秒）") from exc
        except OSError as exc:
            raise ArchiveError(f"归档启动失败：{exc}") from exc
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "").strip()[-300:] or "无输出"
            raise ArchiveError(f"scan-inbox 返回 {proc.returncode}：{msg}")
        # 生成 md 时已留一份字节，归档会把它搬出 inbox，不能读原路径
        token = "local-" + hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]
        md_rel = next((f.get("md") for t, f in _entries(root) if t == token), None)
        file_rel = md_rel or f"vault-shared/md/{category}/{path.stem}/{path.stem}.md"
        return {"ok": True, "token": token, "title": title, "category": category,
                "file": file_rel, "cognee": _cognee(root, scripts, md_rel)}
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
