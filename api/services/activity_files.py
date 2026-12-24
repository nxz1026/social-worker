"""活动文件服务：软删除入 `.trash/` 与回收站枚举（供 Web 与 Agent 共用）。"""
from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from api.shared.dashboard_svc import invalidate_dashboard_cache
from api.shared.paths import safe_rel_path
from api.state import TZ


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
