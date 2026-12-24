"""活动文件服务：软删除入 `.trash/` 与回收站枚举（供 Web 与 Agent 共用）。"""
from __future__ import annotations

import hashlib
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from api.shared.dashboard_svc import invalidate_dashboard_cache
from api.shared.paths import safe_rel_path
from api.state import TZ

OVERWRITE_BACKUP_COOLDOWN_SECONDS = 600
OVERWRITE_BACKUP_MAX_KEEP = 3

_HIDDEN_FILE_NAMES = {"activity.yaml", "scores.json", "thumbs.db", "desktop.ini"}
_HIDDEN_DIR_NAMES = {"__pycache__"}
_HIDDEN_FILE_SUFFIXES = (".md", ".markdown", ".tmp", ".bak")


def is_user_visible_name(name: str, *, is_dir: bool = False) -> bool:
    """判断活动内文件/文件夹名是否应对终端使用者展示。"""
    s = str(name or "")
    if not s or s.startswith(".") or s.startswith("_"):
        return False
    low = s.lower()
    if is_dir:
        return low not in _HIDDEN_DIR_NAMES
    if low in _HIDDEN_FILE_NAMES or s.startswith("~$"):
        return False
    if low.endswith(_HIDDEN_FILE_SUFFIXES) or ".bak-" in low or ".bak." in low:
        return False
    return True


def is_user_visible_entry(path: Path) -> bool:
    """判断磁盘条目是否应对终端使用者展示。"""
    return is_user_visible_name(path.name, is_dir=path.is_dir())


class ActivityFileError(Exception):
    """领域错误：status + code + message，由路由层按 Web / Agent 契约转换。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def soft_delete_file(act_dir: Path, rel_in: str) -> tuple[str, str]:
    """将活动内文件移至 `.trash/<时间戳>/`，返回 `(原相对路径, 回收站相对路径)`。"""
    target = safe_rel_path(act_dir, rel_in)
    if not target.is_file():
        raise ActivityFileError(404, "NOT_FOUND", f"文件不存在：{rel_in}")

    rel = target.relative_to(act_dir.resolve())
    if rel.parts and rel.parts[0] == ".trash":
        raise ActivityFileError(400, "VALIDATION", "不能删除回收站里的文件")

    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    dest = act_dir / ".trash" / stamp / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    n = 1
    while dest.exists():
        dest = dest.with_name(f"{dest.stem}-{n}{dest.suffix}")
        n += 1
    shutil.move(str(target), str(dest))
    invalidate_dashboard_cache()
    return rel.as_posix(), dest.relative_to(act_dir).as_posix()


def list_trash_entries(act_dir: Path) -> list[dict[str, Any]]:
    """列出 `.trash/<时间戳>/<原相对路径>` 下全部文件（按删除时间倒序）。"""
    base = act_dir / ".trash"
    if not base.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for p in base.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(base)
        parts = rel.parts
        if len(parts) < 2:
            continue
        stamp, orig = parts[0], "/".join(parts[1:])
        try:
            st = p.stat()
        except OSError:
            continue
        items.append({
            "trash": (Path(".trash") / rel).as_posix(),
            "original": orig,
            "deleted_at": stamp,
            "size": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime, TZ).isoformat(),
        })
    items.sort(key=lambda x: x["deleted_at"], reverse=True)
    return items


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _list_overwrite_backups(trash_dir: Path, filename: str) -> list[tuple[datetime, Path]]:
    """列出 .trash/ 直接子文件中匹配 <时间戳>[-序号]_<filename> 的覆盖备份（按时间倒序）。"""
    if not trash_dir.is_dir():
        return []
    pat = re.compile(rf"^(\d{{8}}-\d{{6}})(?:-\d+)?_{re.escape(filename)}$")
    items: list[tuple[datetime, Path]] = []
    for p in trash_dir.iterdir():
        if not p.is_file():
            continue
        m = pat.match(p.name)
        if not m:
            continue
        try:
            dt = datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=TZ)
        except ValueError:
            continue
        items.append((dt, p))
    items.sort(key=lambda x: (x[0], x[1].name), reverse=True)
    return items


def backup_file_before_overwrite(
    act_dir: Path,
    dest: Path,
    *,
    new_sha256: str = "",
    cooldown_seconds: int = OVERWRITE_BACKUP_COOLDOWN_SECONDS,
    max_keep: int = OVERWRITE_BACKUP_MAX_KEEP,
    now: datetime | None = None,
) -> tuple[str, bool]:
    """覆盖写前按去重 + 冷却期合并 + 数量上限裁剪策略备份至 .trash/。

    返回 (backup_rel, created)：
    - created=True：本次新建了备份文件
    - created=False：命中相同内容去重或冷却期合并，未新建（若有旧快照则返回其路径供撤回）
    """
    if not dest.is_file():
        return "", False

    act_resolved = act_dir.resolve()
    trash_dir = act_dir / ".trash"
    cur_now = now if now is not None else datetime.now(TZ)
    existing = _list_overwrite_backups(trash_dir, dest.name)

    # 规则 A：内容完全相同 → 不新建备份
    if new_sha256:
        try:
            if _file_sha256(dest) == new_sha256:
                reused = existing[0][1].relative_to(act_resolved).as_posix() if existing else ""
                return reused, False
        except OSError:
            pass

    # 规则 B：冷却期合并 → 同文件短时间内连续保存复用编辑会话前的快照
    if cooldown_seconds > 0 and existing:
        latest_dt, latest_path = existing[0]
        if (cur_now - latest_dt).total_seconds() < cooldown_seconds:
            return latest_path.relative_to(act_resolved).as_posix(), False

    # 规则 C：新建备份并按 max_keep 滚动裁剪最早的覆盖备份
    trash_dir.mkdir(parents=True, exist_ok=True)
    stamp = cur_now.strftime("%Y%m%d-%H%M%S")
    backup_dst = trash_dir / f"{stamp}_{dest.name}"
    n = 1
    while backup_dst.exists():
        backup_dst = trash_dir / f"{stamp}-{n}_{dest.name}"
        n += 1
    shutil.copy2(dest, backup_dst)

    if max_keep > 0:
        for _dt, old_path in _list_overwrite_backups(trash_dir, dest.name)[max_keep:]:
            try:
                old_path.unlink(missing_ok=True)
            except OSError:
                pass

    return backup_dst.relative_to(act_resolved).as_posix(), True
