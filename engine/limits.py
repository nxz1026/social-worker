"""上传与解压体积/条目数共享上限。

供 api/ 与 scripts/ 共用，避免界面上传、命令行归档与文档三处漂移。
"""
from __future__ import annotations

# 单个上传文件的字节上限（与 config/api.yaml upload.max_mb=20 对齐）。
MAX_UPLOAD_BYTES = 20 * 1024 * 1024

# 压缩包解压后的累计字节上限与条目数上限（防解压炸弹）。
MAX_EXTRACT_BYTES = 500 * 1024 * 1024
MAX_EXTRACT_ENTRIES = 2000
