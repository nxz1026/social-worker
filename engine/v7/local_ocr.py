"""本地零成本 OCR 适配层（默认进程内懒加载 RapidOCR，可选通过 SW_OCR_PYTHON 指定独立 Python）。

设计准则：
- 进程内优先，零外部仓库路径依赖；
- 线程安全懒加载单例；
- 图片损坏、超时或无可用 OCR 引擎时返回空串 `""`，绝不阻断收件箱主流程。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger("socialwork.v7.local_ocr")

try:
    OCR_TIMEOUT_SECONDS = max(1, int(os.environ.get("SW_OCR_TIMEOUT_SECONDS", "30") or "30"))
except ValueError:
    OCR_TIMEOUT_SECONDS = 30
_CANDIDATE_PYTHONS: tuple[str, ...] = ()

_ENGINE: Any = None
_ENGINE_IMPORT_MISSING = False
_ENGINE_LOCK = threading.Lock()
_INFER_LOCK = threading.Lock()

_SUBPROC_CODE = """
import json, sys
from rapidocr_onnxruntime import RapidOCR
path = sys.argv[1]
eng = RapidOCR()
result, _ = eng(path)
lines = []
if result:
    items = []
    for raw in result:
        try:
            box, text = raw[0], str(raw[1]).strip()
            y = min(float(pt[1]) for pt in box)
            x = min(float(pt[0]) for pt in box)
            if text:
                items.append((y, x, text))
        except Exception:
            continue
    items.sort(key=lambda t: (round(t[0] / 14), t[1]))
    lines = [t[2] for t in items]
print("__OCR__" + json.dumps({"text": "\\n".join(lines)}, ensure_ascii=False))
"""


def _find_ocr_python() -> str | None:
    env_py = os.environ.get("SW_OCR_PYTHON", "").strip()
    if env_py and Path(env_py).is_file():
        return env_py
    for cand in _CANDIDATE_PYTHONS:
        if Path(cand).is_file():
            return cand
    return None


def _get_in_process_engine() -> Any:
    global _ENGINE, _ENGINE_IMPORT_MISSING
    if _ENGINE is not None:
        return _ENGINE
    if _ENGINE_IMPORT_MISSING:
        return None
    with _ENGINE_LOCK:
        if _ENGINE is not None:
            return _ENGINE
        if _ENGINE_IMPORT_MISSING:
            return None
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError:
            _ENGINE_IMPORT_MISSING = True
            return None
        try:
            _ENGINE = RapidOCR()
        except Exception as exc:
            log.warning("RapidOCR 初始化失败（后续请求可重试）: %s", exc)
            return None
    return _ENGINE


def _run_in_process(data: bytes) -> str | None:
    eng = _get_in_process_engine()
    if eng is None:
        return None
    try:
        with _INFER_LOCK:
            result, _ = eng(data)
    except Exception as exc:
        log.debug("RapidOCR 进程内识别失败: %s", exc)
        return ""
    if not result:
        return ""
    items: list[tuple[float, float, str]] = []
    for raw in result:
        try:
            box, text = raw[0], str(raw[1]).strip()
            y = min(float(pt[1]) for pt in box)
            x = min(float(pt[0]) for pt in box)
            if text:
                items.append((y, x, text))
        except Exception:
            continue
    items.sort(key=lambda t: (round(t[0] / 14), t[1]))
    return "\n".join(t[2] for t in items).strip()


def is_available() -> bool:
    """探测当前环境是否存在可用的本地 RapidOCR（进程内或子进程 venv）。"""
    if _get_in_process_engine() is not None:
        return True
    return _find_ocr_python() is not None


def recognize_image_bytes(data: bytes, *, filename: str = "image.jpg") -> str:
    """对图片字节执行本地 OCR，失败/无引擎时优雅降级返回空串。"""
    if not data:
        return ""

    in_proc = _run_in_process(data)
    if in_proc is not None:
        return in_proc

    ocr_py = _find_ocr_python()
    if not ocr_py:
        return ""

    suffix = Path(filename or "image.jpg").suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
        suffix = ".jpg"

    fd, tmp_name = tempfile.mkstemp(prefix="sw-ocr-", suffix=suffix)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(data)
        proc = subprocess.run(
            [ocr_py, "-c", _SUBPROC_CODE, str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=OCR_TIMEOUT_SECONDS,
        )
        if proc.returncode != 0:
            log.debug("RapidOCR 子进程失败: %s", (proc.stderr or "")[-200:])
            return ""
        for line in reversed(proc.stdout.splitlines()):
            if line.startswith("__OCR__"):
                payload = json.loads(line[len("__OCR__"):])
                return str(payload.get("text") or "").strip()
    except Exception as exc:
        log.debug("RapidOCR 子进程异常: %s", exc)
    finally:
        tmp_path.unlink(missing_ok=True)
    return ""
