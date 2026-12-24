"""服务端语音转文字兜底引擎（复用本机 faster-whisper 模型，免重复装依赖）。

调用链：
1. 优先尝试当前 Python 进程直接导入 ``faster_whisper``；
2. 未安装时，调用 ``SW_ASR_PYTHON``（默认探测 ``/home/ubuntu/DSH/sw-bridge/.venv/bin/python``）
   子进程执行转写，共享同一份本地 Whisper 模型缓存。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

log = logging.getLogger("socialwork.asr")

MAX_AUDIO_BYTES = int(os.environ.get("SW_ASR_MAX_BYTES", str(15 * 1024 * 1024)))
DEFAULT_MODEL = os.environ.get("SW_ASR_MODEL", "small")
ASR_TIMEOUT_SECONDS = int(os.environ.get("SW_ASR_TIMEOUT_SECONDS", "60"))

_CANDIDATE_PYTHONS = (
    "/home/ubuntu/DSH/sw-bridge/.venv/bin/python",
    "/srv/sw-bridge/.venv/bin/python",
)


class AsrUnavailableError(RuntimeError):
    """宿主机未安装可用的 faster-whisper 运行环境。"""


_SUBPROC_CODE = """
import json, sys
from faster_whisper import WhisperModel
path, lang, model_name = sys.argv[1], sys.argv[2], sys.argv[3]
model = WhisperModel(model_name, device="cpu", compute_type="int8")
segments, info = model.transcribe(path, language=lang or None, vad_filter=True)
text = "".join(seg.text for seg in segments).strip()
print("__ASR__" + json.dumps({"text": text, "language": info.language or lang}, ensure_ascii=False))
"""


def _find_asr_python() -> str | None:
    env_py = os.environ.get("SW_ASR_PYTHON", "").strip()
    if env_py and Path(env_py).is_file():
        return env_py
    for cand in _CANDIDATE_PYTHONS:
        if Path(cand).is_file():
            return cand
    return None


def _run_in_process(audio_path: Path, language: str, model_name: str) -> dict[str, Any] | None:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return None
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, info = model.transcribe(str(audio_path), language=language or None, vad_filter=True)
    text = "".join(seg.text for seg in segments).strip()
    return {"text": text, "language": getattr(info, "language", None) or language}


def transcribe_audio_bytes(
    data: bytes,
    *,
    filename: str = "audio.m4a",
    language: str = "zh",
    model_name: str | None = None,
) -> dict[str, Any]:
    """把音频字节转写为中文文本；返回 {ok, text, language, engine}。"""
    if not data:
        raise ValueError("音频文件为空")
    if len(data) > MAX_AUDIO_BYTES:
        mb = MAX_AUDIO_BYTES // (1024 * 1024)
        raise OverflowError(f"音频文件超过上限 {mb} MB")

    suffix = Path(filename or "audio.m4a").suffix.lower()
    if suffix not in {".m4a", ".ogg", ".opus", ".wav", ".mp3", ".aac", ".webm", ".flac", ".amr"}:
        suffix = ".m4a"
    lang = (language or "zh").strip() or "zh"
    model = (model_name or DEFAULT_MODEL).strip() or "small"

    fd, tmp_name = tempfile.mkstemp(prefix="sw-asr-", suffix=suffix)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(data)
        in_proc = _run_in_process(tmp_path, lang, model)
        if in_proc is not None:
            return {
                "ok": True,
                "text": in_proc["text"],
                "language": in_proc["language"],
                "engine": "faster-whisper",
            }

        asr_py = _find_asr_python()
        if not asr_py:
            raise AsrUnavailableError("服务端未配置可用的 faster-whisper 语音识别环境")
        proc = subprocess.run(
            [asr_py, "-c", _SUBPROC_CODE, str(tmp_path), lang, model],
            capture_output=True,
            text=True,
            timeout=ASR_TIMEOUT_SECONDS,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()[-300:]
            log.warning("faster-whisper 子进程失败: %s", err)
            raise AsrUnavailableError(f"语音识别执行失败：{err or '未知错误'}")
        for line in reversed(proc.stdout.splitlines()):
            if line.startswith("__ASR__"):
                payload = json.loads(line[len("__ASR__"):])
                return {
                    "ok": True,
                    "text": str(payload.get("text") or "").strip(),
                    "language": str(payload.get("language") or lang),
                    "engine": "faster-whisper",
                }
        raise AsrUnavailableError("语音识别未返回有效结果")
    finally:
        tmp_path.unlink(missing_ok=True)
