"""上传与解压体积/条目数共享上限。

供 api/ 与 scripts/ 共用，避免界面上传、命令行归档与文档三处漂移。
"""
from __future__ import annotations

# 单个上传文件的字节上限（与 config/api.yaml upload.max_mb=20 对齐）。
MAX_UPLOAD_BYTES = 20 * 1024 * 1024

# 压缩包解压后的累计字节上限与条目数上限（防解压炸弹）。
MAX_EXTRACT_BYTES = 500 * 1024 * 1024
MAX_EXTRACT_ENTRIES = 2000

# 单个 Zip/OOXML 成员解压读取上限（50 MiB）
MAX_ZIP_MEMBER_BYTES = 50 * 1024 * 1024


def read_zip_member_bounded(zf, name: str, max_bytes: int = MAX_ZIP_MEMBER_BYTES) -> bytes:
    """Safely read a zip member enforcing an uncompressed byte cap (anti zip-bomb)."""
    info = zf.getinfo(name)
    if info.file_size > max_bytes:
        raise ValueError(f"压缩包成员过大：{name} ({info.file_size} > {max_bytes})")
    with zf.open(info, "r") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"压缩包成员实际解压大小超限：{name}")
    return data
