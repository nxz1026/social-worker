"""核心公共基础模块：哈希计算与台账读取的唯一真相源。

统一收口原本分散在 api/app.py、api/shared/domain.py、scripts/manifest.py、
engine/photos.py、api/status.py 等多处的重复实现，避免同类异常各自定义导致
跨层捕获失效。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

MANIFEST_REL = Path("state") / "manifest.yaml"


class ManifestCorrupt(RuntimeError):
    """台账存在但无法解析 —— 调用方应中止并告警，不得当空台账继续。"""


def manifest_file(root: Path) -> Path:
    """返回台账文件路径：<root>/state/manifest.yaml。"""
    return Path(root) / MANIFEST_REL


def load_manifest(root: Path) -> dict:
    """读取台账。不存在返回空结构；损坏或格式错误抛 ManifestCorrupt。"""
    p = manifest_file(root)
    if not p.is_file():
        return {"files": {}}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (yaml.YAMLError, OSError) as exc:
        from .alert import emit_alert
        emit_alert("manifest_corrupt", "台账文件 manifest.yaml 损坏", f"{p}：{exc}", level="critical")
        raise ManifestCorrupt(f"台账解析失败 {p}：{exc}") from exc
    if not isinstance(data, dict):
        raise ManifestCorrupt(f"台账根节点不是映射：{p}")
    files = data.get("files")
    if files is None:
        data["files"] = {}
    elif not isinstance(files, dict):
        raise ManifestCorrupt(f"台账 files 不是映射：{p}")
    return data


def save_manifest(root: Path, data: dict) -> Path:
    """原子写回台账：<root>/state/manifest.yaml。"""
    p = manifest_file(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".yaml.tmp")
    tmp.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    tmp.replace(p)
    return p


def sha256_of(path: Path, chunk_size: int = 1 << 16) -> str:
    """分块计算文件 SHA-256 十六进制摘要。"""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()
