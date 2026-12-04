"""pytest 全局配置：给每个 pytest 进程一个独立的 basetemp。

背景：pytest.ini 里固定的 `--basetemp=.pytest_tmp` 在多进程并行时（并行
coder、CI 分片）会互相删建同一目录，表现为随机的 FileNotFoundError 或
"Directory not empty"。改成按 pid 隔离，互不干扰。
"""
from __future__ import annotations

import os
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent


def pytest_configure(config):
    """未显式指定 basetemp 时，按 pid 给一个独立目录。"""
    if config.option.basetemp:
        return                      # 命令行/环境已指定，尊重
    root = _REPO / ".pytest_tmp"
    _prune_old(root)                # 顺手清掉闲置 1 天以上的旧目录（见下）
    base = root / f"p{os.getpid()}"
    base.mkdir(parents=True, exist_ok=True)
    config.option.basetemp = str(base)


def _prune_old(root: Path, max_age_seconds: int = 24 * 3600) -> None:
    """清掉闲置一天以上的旧 basetemp。

    2026-12-04 审计 P3：按 pid 隔离后没人回收，.pytest_tmp 长到了 6.1 GB /
    594 个目录。按 mtime 判闲置，绝不碰当前活着的进程的目录。
    """
    import shutil
    import time

    if not root.is_dir():
        return
    cutoff = time.time() - max_age_seconds
    for child in root.iterdir():
        try:
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass
