#!/usr/bin/env python3
"""飞书「未分类」→ 分类 → 转 md → 归档 → Cognee 索引。

流程
  1. lark-cli drive +pull 未分类/ → inbox/
  2. 逐文件：转 md（临时目录）→ 读内容 → LLM 分类（项目 + 类别）
  3. 原件 → sources/projects/<项目>/<类别>/
     md   → vault-<项目>/md/<类别>/<文档名>/<文档名>.md（顶部插原件链接）
     图片 → 只存档（默认 archive_only）：命名 <日期>-<单位>-<内容关键词>.<ext>，
            源文件落 sources/projects/<项目>/<类别>/、副本落 vault media/，
            并产一份「档案条目」md（只有日期 + 单位 + 源文件路径，不含 OCR 正文）
            喂 Cognee 建关系；文件名里既没有日期也没有单位 → 落 _待确认（未分类），
            由每天 22:00 的审计汇总提醒人工处理（见 name_parse.py）
            「要OCR/」目录的图片仍走 OCR：md 内嵌图 + OCR 正文
  4. 飞书 +move → 已分类/<项目>/<类别>/
  5. 写 state/manifest.yaml（幂等 + 变更检测）
  6. cognee add + cognify

用法
  python3 scan-inbox.py                 # 扫描并处理
  python3 scan-inbox.py --dry-run       # 只报计划
  python3 scan-inbox.py --no-cognify    # 不重建图谱
  python3 scan-inbox.py --verbose       # 打印分类理由
  python3 scan-inbox.py --config <path> # 指定配置文件（默认 config/config.yaml）

路径与容器名来自 config/config.yaml（见 scripts/config.py）。
"""

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path, PurePosixPath

import yaml

from config import load_config

# M4：错误队列 / 通知 / 重试（同目录模块）
import error_queue as _eq  # noqa: E402
import manifest as _mf  # noqa: E402
import notify as _notify  # noqa: E402
import retry as _retry  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent

# 仓库根在 scripts/ 的上一级；动态项目规则和 API/archive 共用 engine.dynamic_projects
sys.path.insert(0, str(SCRIPT_DIR.parent))
from engine import dynamic_projects as _dp_dyn  # noqa: E402


def _load_convert_md():
    """convert-md.py 带连字符，不能直接 import，用 importlib 加载。"""
    spec = importlib.util.spec_from_file_location("convert_md", SCRIPT_DIR / "convert-md.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_classify_rules():
    """加载同目录的 classify_rules.py（M2 规则层）。"""
    spec = importlib.util.spec_from_file_location("classify_rules", SCRIPT_DIR / "classify_rules.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_image_policy():
    """加载同目录的 image_policy.py（M1 图片闸门）。"""
    spec = importlib.util.spec_from_file_location("image_policy", SCRIPT_DIR / "image_policy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_audit_log():
    """加载同目录的 audit_log.py（审计日志写入口）。"""
    spec = importlib.util.spec_from_file_location("audit_log", SCRIPT_DIR / "audit_log.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_name_parse():
    """加载同目录的 name_parse.py（M10 文件名解析层）。"""
    spec = importlib.util.spec_from_file_location("name_parse", SCRIPT_DIR / "name_parse.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_cm = _load_convert_md()
_cr = _load_classify_rules()
_ip = _load_image_policy()
_al = _load_audit_log()
_np = _load_name_parse()
CONVERTIBLE = _cm.CONVERTIBLE
TEXTUAL = _cm.TEXTUAL
MEDIA = _cm.MEDIA
IMAGE_EXTS = _cm.IMAGE_EXTS
convert_pandoc = _cm.convert_pandoc
convert_docling = _cm.convert_docling
normalize_images = _cm.normalize_images
insert_links = _cm.insert_links

CFG = None
ROOT = None
CONFIG_PATH = None
MANIFEST_PATH = None
INBOX = None
PENDING = None
COGNEE_CONTAINER = None
RECONCILE_PY = SCRIPT_DIR / "reconcile.py"
TZ = timezone(timedelta(hours=8))


def _apply_config(path: str | None = None) -> None:
    """加载配置并刷新模块级路径（--config 覆盖时再次调用）。"""
    global CFG, ROOT, CONFIG_PATH, MANIFEST_PATH, INBOX, PENDING, COGNEE_CONTAINER
    CFG = load_config(path)
    ROOT = CFG.root
    CONFIG_PATH = ROOT / "feishu-flow.yaml"
    MANIFEST_PATH = ROOT / "state" / "manifest.yaml"
    INBOX = ROOT / "inbox"
    PENDING = ROOT / "sources" / "_待确认"
    COGNEE_CONTAINER = CFG.container
    # 转换器模块的 root/container 也同步（scan-inbox 直接调用它的转换函数）
    _cm.apply_config(CFG)


_apply_config()

CLASSIFY_PROMPT = """你是社工知识库的分类助手。根据文件名和内容摘要，判断这份文件属于哪个项目、哪个类别。

## 项目（必须三选一）
- 花都：花都社区的项目资料
- 惠民：惠民社区的项目资料
- 共享：跨项目通用资料、政策文件、上级通知

## 类别（必须七选一）
- 发票票据：发票、收据、报销凭证、采购清单、费用明细
- 项目计划：项目方案、申报书、年度计划、策划书、预算
- 项目执行：活动记录、会议纪要、进展表、推文、总结
- 日常工作佐证：台账、签到表、走访记录、走访照片说明
- 政策文件：上级文件、法规、通知、办法、标准
- 时事资讯：行业动态、本地/外地优秀项目报道、培训与学习机会、招聘与活动通知（非本机构项目档案；政策原文/通知/办法一律归政策文件）
- 其他：无法归入以上类别

## 输入
文件名：{name}
内容摘要：
{preview}

## 输出
只输出 JSON，不要任何解释：
{{"project": "花都|惠民|共享", "category": "发票票据|项目计划|项目执行|日常工作佐证|政策文件|其他|时事资讯", "confidence": 0.0到1.0, "reason": "一句话理由", "title": "图片主题词：2-8 个汉字，用 - 连接（如 宣传栏-微网实格公示）；非图片文件留空字符串"}}"""

OCR_SCRIPT = r"""
import sys
from rapidocr import RapidOCR

engine = RapidOCR()
out = engine(sys.argv[1])

# rapidocr 3.x 返回 RapidOCROutput（.txts 是文本元组）；旧版返回 (result, elapse)
txts = getattr(out, "txts", None)
if txts is None:
    txts = out[0] if isinstance(out, tuple) else []

for txt in (txts or []):
    print(txt)
"""


def log(msg: str) -> None:
    print(msg, flush=True)


def flock_file(filename: str, timeout: float, what: str):
    """拿 state/ 下的全局互斥锁；拿到返回 fd，等超时返回 None。

    整条归档链路（拉取 → 分类 → 转 md → 飞书搬运 → 写台账）以前只在写台账那一下
    加锁，扫描和飞书搬运是全裸的：并发上传时两个进程会同时处理同一批文件、互相
    抢飞书目录，再叠加各自的 reconcile 就把机器拖死。这里用一把进程级 flock 串起来。
    fd 由调用方持有，进程退出时内核自动释放，异常路径不会留下死锁。
    """
    path = ROOT / "state" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    deadline = time.time() + max(0.0, float(timeout))
    waited = False
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not waited:
                log(f"· 等待{what}锁（另一个进程正在跑）")
                waited = True
            if time.time() >= deadline:
                os.close(fd)
                log(f"  ! 等{what}锁超过 {timeout:.0f}s，本次放弃")
                return None
            time.sleep(0.5)
            continue
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"pid={os.getpid()} at={datetime.now(TZ).isoformat(timespec='seconds')}\n"
                         .encode())
        except OSError:
            pass
        if waited:
            log(f"· 已拿到{what}锁")
        return fd


def funlock(fd) -> None:
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_yaml(path: Path, default):
    if not path.is_file():
        return default
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or default
    except Exception as exc:
        log(f"  ! 读取 {path} 失败：{exc}")
        return default


def _mask_rel(rel: str) -> str:
    """日志/通知里用的文件名脱敏：保留目录与扩展名，文件名换 hash。

    审计与错误队列仍保留原始 `file` 供本机定位（文件已 0600），
    但发到飞书的消息只带脱敏后的名字。
    """
    p = PurePosixPath(str(rel or "").replace("\\", "/"))
    digest = hashlib.sha256(p.stem.encode("utf-8")).hexdigest()[:8]
    return str(p.with_name(f"{digest}{p.suffix}")) if p.name else "?"


def _save_manifest_entry(manifest: dict, token: str) -> dict:
    """锁内把当前文件的条目合并回最新台账，返回合并后的台账。

    不能直接 `save_yaml(manifest)`：那份 manifest 是整轮开始时读的，
    期间 reconcile / API 可能已经改过别的条目，整份覆盖会丢更新。
    """
    with _mf.lock(MANIFEST_PATH):
        fresh = _mf.load(MANIFEST_PATH)
        fresh.setdefault("files", {})[token] = manifest["files"][token]
        _mf.save(MANIFEST_PATH, fresh)
        return fresh


def load_llm() -> dict:
    env = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return {
        "endpoint": env.get("LLM_ENDPOINT", ""),
        "key": env.get("LLM_API_KEY", ""),
        "model": env.get("LLM_MODEL", "").split("/")[-1],
    }


# ---------- 飞书 ----------

def lark(args: list[str], timeout: int = 1800) -> dict:
    cmd = ["lark-cli"] + args + ["--as", "user", "--format", "json"]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    out = proc.stdout or ""
    starts = [i for i in (out.find("{"), out.find("[")) if i >= 0]
    if proc.returncode != 0 or not starts:
        raise RuntimeError((proc.stderr or out).strip()[:500])
    return json.loads(out[min(starts):])


def pull_inbox(inbox_token: str) -> list[dict]:
    data = _retry.retry(
        # 飞书里允许同目录重名（同一份文件被上传两次、或归档推项目根时撞名），
        # 默认 fail 会让整个扫描在拉取阶段就死掉。取 newest：同名只认最新那份，
        # 归档本体在飞书另一处已有备份，这里拉下来只是为了触发处理。
        lambda: lark(["drive", "+pull", "--local-dir", "inbox", "--folder-token", inbox_token,
                      "--on-duplicate-remote=newest"]),
        label="拉取未分类", log=lambda m: print(m, flush=True))
    return (data.get("data") or {}).get("items") or []


def move_to_archive(file_token: str, dest_folder: str) -> None:
    _retry.retry(
        lambda: lark(["drive", "+move", "--file-token", file_token, "--type", "file",
                      "--folder-token", dest_folder]),
        label="移入已分类", log=lambda m: print(m, flush=True))


def upload_to_archive(rel_path: str, dest_folder: str) -> str:
    """本地文件上传一份到飞书「已分类」，返回 file_token（拿不到返回空串）。

    本地文件（archive.py 放进 inbox/ 的）飞书侧没有对应条目，
    只能 +upload 新建一份；飞书来源的走 +move。
    """
    data = _retry.retry(
        lambda: lark(["drive", "+upload", "--file", rel_path, "--folder-token", dest_folder]),
        label="上传已分类", log=lambda m: print(m, flush=True))
    return ((data.get("data") or {}).get("file_token")
            or data.get("file_token") or "")


def _enqueue(rel, message, sink, root=None, log=None, **extra) -> None:
    """写错误队列；是**新的**错误才加进 `sink`（用于事后一次性告警）。

    队列挂掉不该拖垮归档 —— 只告警。
    """
    try:
        extra = {**extra, "display": _mask_rel(rel)}
        entry, is_new = _eq.add(root or ROOT, file=rel, error=message, extra=extra, log=log)
        if is_new:
            sink.append(entry)
    except Exception as exc:  # noqa: BLE001
        if log:
            log(f"  ! 错误队列入队失败：{exc}")


def _alert_errors(entries, root=None, log=None) -> bool:
    """有新的未处理错误 → **立刻**发飞书，不等用户来查。

    返回是否发送成功。通知失败时主流程会以非零退出码结束，
    让 systemd / 监控能看见 —— 不能只打一行 stderr。
    """
    if not entries:
        return True
    lines = [f"⚠️ 社工知识库：{len(entries)} 个文件处理失败，需要你看一下", ""]
    for e in entries[:10]:
        lines.append(f"· {e.get('display') or e.get('file')} — {e.get('error')}")
    if len(entries) > 10:
        lines.append(f"… 另有 {len(entries) - 10} 条")
    lines += ["", "明细：python3 scripts/fallback.py --list"]
    try:
        ok = _notify.send("\n".join(lines), root or ROOT)
        if log:
            log("  ✓ 已发飞书告警" if ok else "  ! 飞书告警发送失败（退出码将非零）")
        return ok
    except Exception as exc:  # noqa: BLE001
        if log:
            log(f"  ! 飞书告警异常：{exc}")
        return False


def _alert_pending(entries, root=None, log=None) -> bool:
    """本次新转入 `_待确认` 的文件 → 一并提醒，避免用户不知道有东西卡住。"""
    if not entries:
        return True
    lines = [f"📥 社工知识库：{len(entries)} 个文件转入待确认，需要人工定项目/类别", ""]
    for e in entries[:10]:
        lines.append(f"· {e.get('display') or e.get('file')} — {e.get('note') or '置信度不足'}")
    if len(entries) > 10:
        lines.append(f"… 另有 {len(entries) - 10} 个")
    lines += ["", "处理：在管理界面「待确认」里定项目，或运行 scripts/fallback.py --list"]
    try:
        ok = _notify.send("\n".join(lines), root or ROOT)
        if log:
            log("  ✓ 已发待确认提醒" if ok else "  ! 待确认提醒发送失败")
        return ok
    except Exception as exc:  # noqa: BLE001
        if log:
            log(f"  ! 待确认提醒异常：{exc}")
        return False


# ---------- 内容提取 ----------

def ocr_image(src: Path) -> str:
    tmp = f"/tmp/ocr-{os.getpid()}"
    subprocess.run(["docker", "exec", COGNEE_CONTAINER, "mkdir", "-p", tmp], capture_output=True)
    subprocess.run(["docker", "cp", str(src), f"{COGNEE_CONTAINER}:{tmp}/img"], capture_output=True)
    run = subprocess.run(
        ["docker", "exec", "-i", COGNEE_CONTAINER, "/app/.venv/bin/python", "-", f"{tmp}/img"],
        input=OCR_SCRIPT, capture_output=True, text=True, timeout=600,
    )
    subprocess.run(["docker", "exec", COGNEE_CONTAINER, "rm", "-rf", tmp], capture_output=True)
    if run.returncode != 0:
        return ""
    return (run.stdout or "").strip()


def extract(src: Path, tmpdir: Path) -> dict:
    """把文件转成可读文本，返回 {converter, text, outdir}。"""
    ext = src.suffix.lower()
    outdir = tmpdir / "out"
    outdir.mkdir(parents=True, exist_ok=True)
    if ext in CONVERTIBLE:
        outname = src.stem + ".md"
        if CONVERTIBLE[ext] == "pandoc":
            text = convert_pandoc(src, outdir, outname)
        else:
            text = convert_docling(src, outdir, outname)
        return {"converter": CONVERTIBLE[ext], "text": text, "outdir": outdir}
    if ext in TEXTUAL:
        return {"converter": "copy", "text": src.read_text(encoding="utf-8", errors="replace"),
                "outdir": outdir}
    if ext in MEDIA:
        text = ocr_image(src) if ext in IMAGE_EXTS else ""
        return {"converter": "media", "text": text, "outdir": outdir}
    return {"converter": "unknown", "text": "", "outdir": outdir}


# ---------- 分类 ----------

def classify(name: str, preview: str, llm: dict, projects: dict, categories: list[str],
             verbose: bool = False) -> dict:
    prompt = CLASSIFY_PROMPT.format(name=name, preview=(preview or "(无文本内容)")[:3000])
    body = {
        "model": llm["model"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 400,
    }
    req = urllib.request.Request(
        llm["endpoint"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {llm['key']}", "Content-Type": "application/json"},
    )
    fallback = {"project": "", "category": "其他", "confidence": 0.0, "reason": ""}
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
        content = data["choices"][0]["message"]["content"]
    except Exception as exc:
        log(f"  ! 分类请求失败：{exc}")
        fallback["reason"] = f"LLM 失败：{exc}"
        return fallback

    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < start:
        fallback["reason"] = "LLM 未返回 JSON"
        log(f"  ! 分类降级：{fallback['reason']}（{content[:80]!r}）")
        return fallback
    try:
        result = json.loads(content[start:end + 1])
    except json.JSONDecodeError:
        fallback["reason"] = "JSON 解析失败"
        log(f"  ! 分类降级：{fallback['reason']}（{content[:80]!r}）")
        return fallback

    label = str(result.get("project", "")).strip()
    category = str(result.get("category", "")).strip()
    project = next((k for k, v in projects.items() if v["label"] == label), "")
    if category not in categories:
        category = "其他"
    try:
        confidence = float(result.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0
    result.update({"project": project, "category": category, "confidence": confidence,
                   "title": str(result.get("title", "") or "").strip()})
    if verbose:
        log(f"     {label or '?'} / {category}  置信度 {confidence:.2f}  {result.get('reason', '')}")
    return result


# ---------- 归档 ----------

def find_project_key(value: str, projects: dict, labels: dict | None = None) -> str | None:
    """中文项目全名（或项目根目录名）→ feishu-flow.yaml 的 key。

    meta.json 里的 project 可能来自 API（中文全名，如「花都社区保障资金项目」）
    或手工 CLI（直接写 key）。这里只在「唯一命中」时才归一：
    1. 原值本身就是 key → 原样返回；
    2. 反过来包含某个 key 的全名；
    3. 命中 label 或 label 去掉「社区」后的特征词（惠民 / 花都保障 / 花都激励 / 共享）；
    4. 用 project_aliases.yaml 的关键词打分，唯一最高分才算。
    多个候选同等命中时返回 None，宁可报错也不猜错项目。
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw in projects:
        return raw
    labels = labels or {}

    def _covered(name: str) -> bool:
        if name in raw:
            return True
        short = name.replace("社区", "")
        return len(short) >= 2 and short in raw.replace("社区", "")

    hits = [k for k in projects if _covered(str(k))]
    for k in projects:
        lab = str(labels.get(k) or "")
        if lab and lab != k and _covered(lab) and k not in hits:
            hits.append(k)
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        return None
    try:
        rules = _cr.load_rules(ROOT / "config")
    except Exception:
        return None
    scored = []
    for k, kws in (rules.get("projects") or {}).items():
        score = sum(raw.count(str(w)) for w in (kws or []) if w)
        if score:
            scored.append((score, k))
    scored.sort(reverse=True)
    if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1]
    return None


def entity_names(project: str) -> list[str]:
    names: set[str] = set()
    for path in (ROOT / "entities.yaml", ROOT / "sources" / "projects" / project / "entities.yaml"):
        if not path.is_file():
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        if isinstance(data, dict):
            for v in data.values():
                if isinstance(v, list):
                    names.update(str(x).strip() for x in v if str(x).strip())
        elif isinstance(data, list):
            names.update(str(x).strip() for x in data if str(x).strip())
    return sorted((n for n in names if len(n) >= 2), key=len, reverse=True)


def unique_dir(parent: Path, stem: str, token: str) -> Path:
    d = parent / stem
    if d.exists():
        d = parent / f"{stem}-{token[:6]}"
    return d


# ---------- 日常工作佐证图片命名 ----------

WORK_PHOTO_CATEGORY = "日常工作佐证"


def exif_date(src: Path) -> str:
    """读 EXIF 拍摄日期（YYYY-MM-DD），失败返回空串。"""
    try:
        from PIL import Image
        with Image.open(src) as im:
            exif = im.getexif()
            raw = exif.get(0x9003) or exif.get(0x0132)  # DateTimeOriginal / DateTime
        if raw:
            return str(raw).split(" ")[0].replace(":", "-")
    except Exception:
        pass
    return ""


def file_date(src: Path) -> str:
    """退路：文件 mtime（飞书落盘时间）。"""
    return datetime.fromtimestamp(src.stat().st_mtime, TZ).strftime("%Y-%m-%d")


def auto_image_name(src: Path, title: str = "", name_date: str = "",
                    unit_label: str = "", content_hint: str = "") -> str:
    """只存档图片命名：<日期>-<单位>-<内容关键词>.<ext>。

    日期优先用文件名里解析到的（M10：手写资料只信文件名），其次 EXIF 拍摄时间，
    最后文件 mtime；单位取文件名命中的项目关键词；内容关键词取文件名去掉日期/
    单位/噪声后的残留，残留为空才用分类调用给的 title（规则层路径没有 title）。
    """
    date = (name_date or "").strip() or exif_date(src) or file_date(src)
    content = (content_hint or title or "").strip()
    stem = "-".join(x for x in (date, (unit_label or "").strip(), content) if x) or "日常工作"
    stem = re.sub(r'[\\/:*?"<>|\s]+', "-", stem).strip("-")
    return stem + src.suffix.lower()


def unique_dest(dest: Path, digest: str) -> Path:
    """同名但内容不同时加序号，避免覆盖（只存档图片按日期命名，同一天多张会撞名）。"""
    if not dest.exists():
        return dest
    try:
        if sha256_of(dest) == digest:
            return dest                      # 同一个文件，覆盖无害
    except OSError:
        pass
    for i in range(2, 1000):
        cand = dest.with_name(f"{dest.stem}-{i}{dest.suffix}")
        if not cand.exists():
            return cand
        try:
            if sha256_of(cand) == digest:
                return cand
        except OSError:
            pass
    return dest.with_name(f"{dest.stem}-{os.getpid()}{dest.suffix}")


def image_entry_md(src: Path, name: str, decision: dict, cfg: dict,
                   name_info: dict, original: str, ocr_text: str = "") -> str:
    """手写/图片资料的「档案条目」正文（不含顶部原件链接，由 header 提供）。

    只写文件名元数据：日期 + 单位 + 源文件路径。这两样是喂给 Cognee 的实体，
    检索「某天 / 某个社区的照片」能回到原件 —— 不依赖 OCR 是否识别得出内容。
    """
    projects = cfg["projects"]
    project = decision.get("project") or ""
    label = projects[project]["label"] if project else "待确认"
    info = name_info or {}
    lines = [
        f"# 档案条目：{name}", "",
        f"- 日期：{info.get('date') or '未知'}",
        f"- 单位：{info.get('unit_label') or label}",
        f"- 项目：{label}（{project or '未定'}）",
        f"- 类别：{decision.get('category', '')}",
        f"- 原文件名：{src.name}",
        f"- 源文件：{original}",
        "- 资料类型：图片 / 手写资料，未做 OCR",
    ]
    if info.get("content"):
        lines.append(f"- 内容关键词：{info['content']}")
    if decision.get("title"):
        lines.append(f"- 主题：{decision['title']}")
    lines += ["", "> 本条目由文件名元数据生成（日期 + 单位 + 源文件路径），不含 OCR 正文",
              "> —— 手写资料识别不可靠，找原件请按上面的「源文件」路径。"]
    if ocr_text.strip():
        lines += ["", "## OCR（仅「要OCR/」目录开启时才有）", "", ocr_text.strip()]
    lines.append("")
    return "\n".join(lines)


def _is_work_photo(src: Path, action: str | None, category: str, project: str) -> bool:
    """只归档：日常工作佐证图片，或 M1 判定 archive_only 的图片。"""
    return src.suffix.lower() in IMAGE_EXTS and (
        action == "archive_only"
        or (bool(project) and category == WORK_PHOTO_CATEGORY)
    )


def _archive_name(src: Path, work_photo: bool, decision: dict,
                  name_info: dict) -> str:
    """归档文件名：只存档图片按文件名元数据改名，其余保持原名。"""
    if work_photo and name_info and not _np.usable(name_info):
        # 未分类：文件名里既没日期也没单位，不编造日期（否则 mtime 会冒充资料日期），
        # 保持原文件名，人工在 _待确认/ 里一眼能对上
        return src.name
    if work_photo:
        return auto_image_name(src, decision.get("title", ""),
                               name_date=name_info.get("date", ""),
                               unit_label=name_info.get("unit_label", ""),
                               content_hint=name_info.get("content", ""))
    return src.name


def _archive_header(name: str, token: str, label: str, category: str,
                    cfg: dict, is_local: bool) -> str:
    """md 顶部原件行：本地来源写文件名，飞书来源写链接。"""
    if is_local:
        return f"> 原件：{name}\n>\n> 分类：{label} / {category}\n\n"
    url = cfg["feishu"]["url_template"].format(token=token)
    return f"> 原件：[{name}]({url})\n>\n> 分类：{label} / {category}\n\n"


def _archive_targets(project: str, category: str, project_labels: dict,
                     projects: dict) -> tuple[str, Path | None]:
    """原件目录与 vault：有项目落 sources/projects/<中文项目名>/<类别>/，否则 _待确认。"""
    if project:
        # 原件按**中文项目名**落目录（= projects/ 下的目录名）：
        # `资料存放说明.md` 写的就是 sources/projects/<项目>/<类别>/。
        # 2026-12-02 前这里用的是 feishu-flow 的 key，把「花都简报」存进了
        # sources/projects/huadu_baozhang/，与 projects/ 目录对不上。
        project_dir = project_labels.get(project) or project
        return (f"sources/projects/{project_dir}/{category}",
                ROOT / projects[project]["vault"])
    # 未分类：原件落 sources/_待确认/<类别>/（与 PENDING、fallback.py 保持一致）
    return f"sources/_待确认/{category}", None


def _archive_place_original(src: Path, name: str, digest: str, original_dir: str,
                            work_photo: bool) -> Path:
    """原件落位（只存档图片按日期命名，同一天多张会撞名 → unique_dest 加序号）。"""
    dest_dir = ROOT / original_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = unique_dest(dest_dir / name, digest) if work_photo else dest_dir / name
    shutil.copy2(src, dest)
    # lark-cli 落地的文件是 600，Cognee 容器 uid=1000 读不到
    os.chmod(dest, 0o644)
    return dest


def _archive_photo_md(md_dir: Path, md_stem: str, header: str, src: Path, name: str,
                      digest: str, decision: dict, cfg: dict, name_info: dict,
                      conv: dict, entry: dict, project: str, vault: Path | None,
                      category: str) -> None:
    """只存档图片：有项目才往 vault media 放副本，并按文件名元数据建档案条目。"""
    if not project:
        return
    media_dir = vault / "media" / category
    media_dir.mkdir(parents=True, exist_ok=True)
    media = unique_dest(media_dir / name, digest)
    shutil.copy2(src, media)
    os.chmod(media, 0o644)
    entry["media"] = _mf.rel_posix(media, ROOT)
    log(f"     → {entry['media']}")
    # M10：手写/图片资料按文件名元数据建「档案条目」，喂 Cognee 建日期+单位关系
    body = image_entry_md(src, name, decision, cfg, name_info,
                          entry["original"], ocr_text=conv.get("text", ""))
    md_file = md_dir / (md_stem + ".md")
    md_file.write_text(header + body, encoding="utf-8")
    entry["md"] = _mf.rel_posix(md_file, ROOT)
    log(f"     → {entry['md']}（文件名元数据条目）")


def _archive_text_md(md_dir: Path, md_stem: str, header: str, conv: dict,
                     project: str, src: Path, name: str, entry: dict) -> str | None:
    """按转换器写正文 md；不支持的格式返回 "unsupported"。"""
    if conv["converter"] == "media":
        media_dir = md_dir / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, media_dir / name)
        os.chmod(media_dir / name, 0o644)
        body = f"![](media/{name})\n"
        if conv["text"]:
            body += f"\n## OCR\n\n{conv['text']}\n"
        (md_dir / (md_stem + ".md")).write_text(header + body, encoding="utf-8")
    elif conv["converter"] in {"pandoc", "docling"}:
        text = normalize_images(conv["text"], conv["outdir"])
        text, hits = insert_links(text, entity_names(project))
        entry["links"] = hits
        (md_dir / (md_stem + ".md")).write_text(header + text, encoding="utf-8")
    elif conv["converter"] == "copy":
        text, hits = insert_links(conv["text"], entity_names(project))
        entry["links"] = hits
        (md_dir / (md_stem + ".md")).write_text(header + text, encoding="utf-8")
    else:
        entry["status"] = "unsupported"
        log(f"  ! 不支持的格式：{name}")
        return "unsupported"
    return None


def _archive_feishu(entry: dict, project: str, category: str, decision: dict,
                    cfg: dict, projects: dict, token: str, is_local: bool,
                    dest: Path, md_dir: Path, md_stem: str, name: str,
                    no_feishu: bool) -> None:
    """飞书归档：飞书来源 +move；本地来源 +upload；未分类只标 pending_review。"""
    if not project:
        entry["status"] = "pending_review"
        if decision.get("pending_reason"):
            entry["note"] = decision["pending_reason"]
        why = decision.get("pending_reason") or "置信度不足"
        log(f"  ! {name} {why}，落 _待确认/{category}/")
        return
    # 目标目录：优先用项目根（folder），做到「项目级隔离」即可 ——
    # 用户 2026-11-21 定：飞书只用来备份源文件，目录不必与类别一一对照，
    # 只要能从 md 找到源文件。旧配置的 category_folders[类别] 结构
    # 在 11-18 项目重构后已不存在，退而求其次才用它。
    _proj = projects[project]
    dest_folder = (_proj.get("folder")
                   or (cfg.get("category_folders", {}).get(_proj["label"], {})
                       .get(category)))
    if _proj.get("dynamic") and not dest_folder:
        # 新项目还没配飞书目录：按约定只落本地，不能让整轮归档失败
        no_feishu = True
    if not dest_folder and not no_feishu:
        raise RuntimeError(f"飞书目标目录未配置：项目 {project}")
    try:
        if no_feishu:
            # --no-feishu：本地与飞书来源都不碰飞书，只做本地归档。
            # 原实现把本地文件错走 move_to_archive(token=None) → 飞书 1061003 not found。
            entry["note"] = "已跳过飞书归档（--no-feishu）"
        elif is_local:
            ft = upload_to_archive(str(dest.relative_to(ROOT)), dest_folder)
            if ft:
                entry["feishu_token"] = ft
                # md 顶部补原件链接（和飞书来源的 md 保持一致）
                md_file = md_dir / (md_stem + ".md")
                if md_file.exists():
                    url = cfg["feishu"]["url_template"].format(token=ft)
                    txt = md_file.read_text(encoding="utf-8")
                    md_file.write_text(
                        txt.replace(f"> 原件：{name}", f"> 原件：[{name}]({url})", 1),
                        encoding="utf-8")
        else:
            move_to_archive(token, dest_folder)
        entry["status"] = "done"
        entry["archived_at"] = datetime.now(TZ).isoformat(timespec="seconds")
    except Exception as exc:
        entry["status"] = "pending"
        entry["error"] = f"归档失败：{exc}"
        log(f"  ! {name} 归档失败：{exc}")


def archive_one(src: Path, token: str, digest: str, decision: dict, cfg: dict,
                manifest: dict, conv: dict, dry_run: bool, llm: dict,
                action: str | None = None, name_info: dict | None = None,
                project_labels: dict | None = None, no_feishu: bool = False) -> str:
    projects = cfg["projects"]
    project = decision["project"]
    category = decision["category"]
    if project_labels is None:
        project_labels = {k: v.get("label", k) for k, v in projects.items()}
    name_info = name_info or {}
    # 命名与建索引只吃**文件名**元数据（M10），不依赖 OCR。
    work_photo = _is_work_photo(src, action, category, project)
    name = _archive_name(src, work_photo, decision, name_info)
    label = projects[project]["label"] if project else "待确认"
    is_local = token.startswith("local-")   # 手工放进 inbox/ 的，飞书侧没有对应文件
    header = _archive_header(name, token, label, category, cfg, is_local)
    original_dir, vault = _archive_targets(project, category, project_labels, projects)

    if dry_run:
        log(f"  [dry-run] {name} → {original_dir}/{name}")
        return "dry-run"

    entry = manifest["files"].setdefault(token, {})
    entry.update({
        "name": name, "project": project, "category": category,
        "original": f"{original_dir}/{name}", "sha256": digest, "size": src.stat().st_size,
        "status": "pending", "converter": conv["converter"],
        "seen_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "detected_project": decision.get("detected_project"),
        # 上传名与规范化名分开留：图片会被改名（日期-单位-关键词），
        # 出问题时还要能按原来的文件名对回客户端
        "original_name": src.name,
    })

    dest = _archive_place_original(src, name, digest, original_dir, work_photo)
    if dest.name != name:
        name = dest.name
        entry["name"] = name
        entry["original"] = f"{original_dir}/{name}"

    # md 目录/文件名统一用**规范化后**的名字：以前用上传原名建目录、台账写改名后的
    # 名字，图片一被改名两边就对不上（按名称关联台账与 md 会漏档）
    md_stem = Path(name).stem
    if project:
        md_dir = unique_dir(vault / "md" / category, md_stem, token)
    else:
        md_dir = unique_dir(PENDING / "_md" / category, md_stem, token)
    md_dir.mkdir(parents=True, exist_ok=True)

    if work_photo:
        _archive_photo_md(md_dir, md_stem, header, src, name, digest, decision, cfg,
                          name_info, conv, entry, project, vault, category)
    else:
        # md 落位
        unsupported = _archive_text_md(md_dir, md_stem, header, conv, project, src,
                                       name, entry)
        if unsupported:
            return unsupported
        entry["md"] = (md_dir.relative_to(ROOT) / (md_stem + ".md")).as_posix()

    # 未分类图片不产 md：md_dir 是上面刚建的空壳，收掉，别在档案里留空目录
    if not entry.get("md"):
        try:
            md_dir.rmdir()
        except OSError:
            pass

    # 飞书归档：飞书来源 +move（原文件搬过去）；本地来源 +upload（飞书侧没有对应条目）
    _archive_feishu(entry, project, category, decision, cfg, projects, token, is_local,
                    dest, md_dir, md_stem, name, no_feishu)
    if entry.get("md"):
        entry["md_sha256"] = sha256_of(ROOT / entry["md"])
    return entry["status"]


# ---------- 主流程 ----------

def _parse_args(argv=None):
    """命令行参数。"""
    ap = argparse.ArgumentParser(description="飞书未分类 → 分类 → md → 归档")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-cognify", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--config", metavar="PATH", help="配置文件路径（默认 config/config.yaml）")
    ap.add_argument("--only", metavar="REL",
                    help="只处理 inbox/ 下的这一个文件（API 上传用，不顺手处理别人刚放的文件）")
    ap.add_argument("--no-pull", action="store_true", help="不拉飞书未分类，只处理本地 inbox/")
    ap.add_argument("--no-feishu", action="store_true",
                    help="不入飞书云盘，只落本机（时事管线用）")
    ap.add_argument("--lock-timeout", type=float, default=300,
                    help="等全局归档锁的秒数（默认 300）")
    return ap.parse_args(argv)


def _load_rules_and_policy():
    """M2 规则层 + M1 图片策略；加载失败只告警，本次全部走 LLM / 不拦图片。"""
    rules = None
    image_policy = None
    rules_dir = CFG.path.parent if getattr(CFG, "path", None) else (ROOT / "config")
    if rules_dir.is_dir():
        try:
            rules = _cr.load_rules(rules_dir)
            log(f"· 规则层已加载：{rules_dir}")
        except Exception as exc:
            log(f"  ! 规则层加载失败，本次全部走 LLM：{exc}")
        try:
            image_policy = _ip.load_policy(rules_dir)
            log(f"· 图片策略：默认 {image_policy.get('default')}")
        except Exception as exc:
            log(f"  ! 图片策略加载失败，本次不拦图片：{exc}")
    return rules, image_policy


def _collect_items(args, cfg) -> list:
    """拉飞书未分类 + 扫本地 inbox/，按 --only 过滤。"""
    if args.no_pull:
        log("=== 跳过飞书拉取（--no-pull）===")
        items = []
    else:
        log("=== 拉取飞书未分类 ===")
        items = pull_inbox(cfg["feishu"]["inbox"])
        log(f"  {len(items)} 个文件" if items else "  (空)")

    # M5：inbox/ 就是待处理队列 —— 文件从飞书拉下来、或 archive.py 手工放进来，
    # 都走同一条处理路径。飞书来的有 token，手工放的用内容 hash 当 key。
    seen = {it.get("rel_path", "") for it in items}
    local_count = 0
    for p in sorted(INBOX.rglob("*")):
        if not p.is_file():
            continue
        if p.name.endswith(".meta.json"):
            continue   # archive.py 写的项目元数据，不是待归档文件
        rel = p.relative_to(INBOX).as_posix()
        if rel in seen:
            continue
        items.append({"file_token": "", "rel_path": rel})
        local_count += 1
    if local_count:
        log(f"  inbox/ 里还有 {local_count} 个本地文件待处理")

    if args.only:
        only = str(args.only).replace("\\", "/")
        only = only[2:] if only.startswith("./") else only.lstrip("/")
        picked = [it for it in items if it.get("rel_path") == only]
        if picked:
            items = picked
            log(f"  · 只处理指定文件：{only}")
        else:
            log(f"  ! 指定文件 {only} 不在待处理列表，改为处理全部 {len(items)} 个")
    return items


def _prune_audit() -> None:
    """审计流水含文件名（可能含居民姓名），按保留期清理，别无限增长。"""
    try:
        removed = _al.prune(ROOT, CFG.audit_retention_days)
        if removed:
            log(f"· 审计流水已清理 {removed} 个过期文件")
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 审计流水清理失败：{exc}")


def _open_error_files() -> set:
    """M4：已经报错过的文件不再重复处理（否则坏文件每 15 分钟重试一次，永久刷日志）。"""
    try:
        return {_mf.normalize_rel(e.get("file") or "") for e in _eq.list_open(ROOT)}
    except Exception:
        return set()


def _record_audit(rel: str, digest: str, size: int, started, action: str | None,
                  **kw) -> None:
    """写一条审计记录。失败只告警 —— 审计挂掉不该拖垮归档。"""
    base = {
        "file": rel, "display": _mask_rel(rel), "sha256": digest, "size": size,
        "action": action or "normal", "md_path": None, "data_id": None,
        "duration_ms": int((datetime.now(TZ) - started).total_seconds() * 1000),
    }
    base.update(kw)
    try:
        _al.append(ROOT, base)
    except Exception as exc:
        log(f"  ! 审计写入失败：{exc}")


def _convert_or_error(rel: str, src: Path, tmpdir: Path, image_policy,
                      digest: str, size: int, started, new_errors: list):
    """决定动作并转换；失败时记审计 + 入队，返回 (None, None)。"""
    action = _ip.decide_action(rel, src.suffix.lower(), image_policy, IMAGE_EXTS)
    if action == "archive_only":
        # M1 闸门：不 OCR、不调视觉模型，直接只存档
        conv = {"converter": "media", "text": "", "outdir": tmpdir / "out"}
        log("     · 只存档（archive_only）：跳过 OCR / 视觉模型")
        return action, conv
    try:
        conv = extract(src, tmpdir)
    except Exception as exc:
        log(f"  ! 转换失败：{exc}")
        brief = _eq.brief_error(exc)
        _record_audit(rel, digest, size, started, action,
                      converter=None, project=None, category=None,
                      confidence=None, status="error",
                      error=f"转换失败：{brief}")
        _enqueue(rel, f"转换失败：{brief}", new_errors, log=log)
        return None, None
    return action, conv


def _parse_name_info(src: Path, action: str | None, ctx: dict) -> dict | None:
    """M10：只存档的图片先从**文件名**取日期与单位 —— 手写资料 OCR 不可靠。"""
    if src.suffix.lower() in IMAGE_EXTS and action == "archive_only":
        name_info = _np.parse(src.name, (ctx["rules"] or {}).get("projects") or {},
                              ctx["project_labels"])
        log(f"     · 文件名解析：{_np.describe(name_info)}")
        return name_info
    return None


def _read_meta(src: Path, ctx: dict) -> tuple[str | None, str]:
    """读 archive.py 写的元数据（指定项目时强制，类别仍自动判）。"""
    projects = ctx["cfg"]["projects"]
    project_labels = ctx["project_labels"]
    categories = ctx["cfg"]["categories"]
    forced_project = None
    forced_category = ""
    meta_path = src.with_name(src.name + ".meta.json")
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            forced_project = meta.get("project")
            forced_category = str(meta.get("category") or "").strip()
            # archive.py 会把「中文项目全名 / 项目根目录名」原样写进 meta
            # （API 上传、手工 CLI 都可能这样传）；本脚本只认 feishu-flow.yaml
            # 的项目 key，不归一就会在 projects[project] 处 KeyError。
            if forced_project and forced_project not in projects:
                _key = find_project_key(forced_project, projects, project_labels)
                if _key:
                    log(f"  · 元数据项目名 {forced_project} → {_key}")
                    forced_project = _key
                else:
                    log(f"  ! 元数据项目「{forced_project}」不在项目清单，忽略")
                    forced_project = None
            if forced_project:
                log(f"  · 指定项目（元数据）：{forced_project}")
            if forced_category:
                log(f"  · 指定类别（元数据）：{forced_category}")
        except Exception:
            pass
    if forced_category and forced_category not in categories:
        log(f"  ! 元数据里的类别「{forced_category}」不在配置清单，忽略")
        forced_category = ""
    return forced_project, forced_category


def _decide(rel: str, conv: dict, src: Path, action: str | None,
            forced_project: str | None, forced_category: str,
            name_info: dict | None, ctx: dict) -> dict:
    """分类：指定项目/类别优先，其次规则层，最后 LLM；低置信度转待确认。"""
    projects = ctx["cfg"]["projects"]
    categories = ctx["cfg"]["categories"]
    min_conf = ctx["min_conf"]
    llm = ctx["llm"]
    verbose = ctx["args"].verbose
    rules = ctx["rules"]
    # 只存档图片：文件名是唯一可靠信息源（archive_only 不取正文，LLM 也无正文可看），
    # 规则层只要求判出**项目**；类别没命中就给默认「日常工作佐证」，不再为此调 LLM。
    is_photo = src.suffix.lower() in IMAGE_EXTS and action == "archive_only"
    decision = None
    if forced_project and forced_category:
        # 项目和类别都由调用方指定：没有要判的东西，不调 LLM（上传链路要快）
        decision = {"project": forced_project, "detected_project": "",
                    "category": forced_category, "confidence": 1.0,
                    "reason": "forced（项目+类别由调用方指定）", "title": ""}
        log(f"  · 指定项目+类别：{forced_project} / {forced_category}（跳过分类）")
    elif forced_project:
        d = classify(rel, conv["text"], llm, projects, categories, verbose)
        d["detected_project"] = d.get("project")   # 覆盖前记录内容识别结果
        d["project"] = forced_project
        d["reason"] = f"forced（内容判定：{d.get('reason') or '无'}）"
        decision = d
        log(f"  · 指定项目 {forced_project} / {decision['category']}"
            f"（内容识别：{d.get('detected_project')}）")
    elif rules is not None:
        decision = _cr.classify_rule(rel, conv["text"], rules, projects, categories,
                                     require_category=not is_photo)
        if decision and is_photo and not decision.get("category"):
            decision["category"] = WORK_PHOTO_CATEGORY
        if decision:
            log(f"  · 规则判定 {decision['project']} / {decision['category']}")
    if not decision:
        decision = classify(rel, conv["text"], llm, projects, categories, verbose)
    if forced_category and decision.get("category") != forced_category:
        decision["category"] = forced_category
    if decision["confidence"] < min_conf and decision["project"] and not forced_project:
        log(f"  ! 置信度 {decision['confidence']:.2f} < {min_conf}，转待确认")
        decision["project"] = ""
    elif forced_project and decision["confidence"] < min_conf:
        # 显式指定项目时不因分类置信度否决项目归属：低置信度只影响 category
        log(f"  ! 置信度 {decision['confidence']:.2f} < {min_conf}，"
            f"但已指定项目 {forced_project}，保留入库（类别 {decision['category']}）")
    if name_info is not None and not _np.usable(name_info):
        # 连文件名都读不出日期也读不出单位 → 未分类，
        # 交给每天 22:00 的审计汇总提醒人工处理（不再猜）
        log("  ! 文件名里既没有日期也没有单位，落未分类（_待确认）")
        decision["project"] = ""
        decision["category"] = decision.get("category") or "其他"
        decision["pending_reason"] = "文件名无日期/单位"
    return decision


def _finish_item(src: Path, rel: str, token: str, digest: str, size: int, started,
                 action: str | None, conv: dict, decision: dict, status: str,
                 ctx: dict) -> dict | None:
    """归档成功后的收尾：清本地副本、记待确认、存台账、写审计。"""
    if status == "done":
        # 飞书侧已归档，清掉本地副本，下次扫描才干净
        src.unlink()
        # 元数据跟着原件一起清：同名文件下次上传不该继承上一次的项目/类别
        try:
            src.with_name(src.name + ".meta.json").unlink()
        except OSError:
            pass
    pending = None
    if status == "pending_review":
        pending = {"file": rel, "display": _mask_rel(rel),
                   "note": decision.get("pending_reason")}
    ctx["manifest"] = _save_manifest_entry(ctx["manifest"], token)
    # 审计日志：每个处理过的文件一条（dry-run 不写盘）
    _record_audit(rel, digest, size, started, action,
                  converter=conv.get("converter"),
                  project=decision.get("project", ""),
                  category=decision.get("category", ""),
                  confidence=decision.get("confidence"),
                  token=token,
                  md_path=ctx["manifest"]["files"].get(token, {}).get("md"),
                  note=decision.get("pending_reason"),
                  status=status)
    return pending


def _process_item(it: dict, ctx: dict) -> tuple[str, dict | None]:
    """处理单个待归档文件。

    返回 (计数类别, 待确认条目)：skip 跳过 / none 失败或找不到 / processed 已处理。
    """
    rel = it.get("rel_path", "")
    src = INBOX / rel
    if not src.is_file():
        log(f"  ! 拉取后找不到 {rel}")
        return "none", None
    # lark-cli 落地的文件是 600，Cognee 容器 uid=1000 读不到，docling 会 PermissionError
    os.chmod(src, 0o644)
    digest = sha256_of(src)
    # 手工放进来的文件没有飞书 token，用内容 hash 当台账 key
    token = it.get("file_token") or f"local-{digest[:16]}"
    manifest = ctx["manifest"]
    prev = manifest["files"].get(token)
    if prev and prev.get("sha256") == digest and prev.get("status") in {"done", "pending_review"}:
        log(f"  = 跳过（已处理）{rel}")
        return "skip", None

    if _mf.normalize_rel(rel) in ctx["open_error_files"]:
        log(f"  = 跳过（已有未处理错误）{rel} —— 处理后用 fallback.py --list 查看")
        return "skip", None

    size = src.stat().st_size
    log(f"\n--- {rel} ({size} B) ---")
    tmpdir = Path(tempfile.mkdtemp(prefix="scan-"))
    started = datetime.now(TZ)
    try:
        action, conv = _convert_or_error(rel, src, tmpdir, ctx["image_policy"],
                                         digest, size, started, ctx["new_errors"])
        if conv is None:
            return "none", None
        name_info = _parse_name_info(src, action, ctx)
        if conv["converter"] in {"pandoc", "docling"}:
            log(f"     converter={conv['converter']}  文本 {len(conv['text'])} 字")
        forced_project, forced_category = _read_meta(src, ctx)
        decision = _decide(rel, conv, src, action, forced_project, forced_category,
                           name_info, ctx)
        try:
            status = archive_one(src, token, digest, decision, ctx["cfg"], manifest, conv,
                                 ctx["args"].dry_run, ctx["llm"], action=action,
                                 name_info=name_info,
                                 project_labels=ctx["project_labels"],
                                 no_feishu=ctx["args"].no_feishu)
        except Exception as exc:  # noqa: BLE001 - 单文件失败不拖垮整轮
            log(f"  ! 归档失败：{exc}")
            brief = _eq.brief_error(exc)
            _record_audit(rel, digest, size, started, action,
                          converter=conv.get("converter"),
                          project=decision.get("project", ""),
                          category=decision.get("category", ""),
                          confidence=decision.get("confidence"),
                          status="error", error=f"归档失败：{brief}")
            _enqueue(rel, f"归档失败：{brief}", ctx["new_errors"], log=log)
            return "none", None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    if status == "dry-run":
        return "none", None
    return "processed", _finish_item(src, rel, token, digest, size, started, action,
                                     conv, decision, status, ctx)


def _reconcile_all(projects: dict) -> None:
    """对账：vault 是真相源，vault 里的增/改/删都从这里传播。"""
    log("\n=== 对账（vault → Cognee / 飞书 / 台账）===")
    for project, pcfg in projects.items():
        try:
            r = _retry.retry(
                lambda p=pcfg: subprocess.run(
                    [sys.executable, str(RECONCILE_PY), "--dataset", p["dataset"]],
                    capture_output=True, text=True),
                label=f"对账 {pcfg['dataset']}", log=log)
        except Exception as exc:  # noqa: BLE001
            log(f"  ! 对账失败：{exc}")
            _enqueue(f"dataset:{pcfg['dataset']}", f"对账失败：{exc}", [], log=log)
            continue
        out = (r.stdout or r.stderr).strip()
        log(f"  {pcfg['dataset']}: {out[-300:]}")


def main() -> int:
    args = _parse_args()

    if args.config:
        try:
            _apply_config(args.config)
        except FileNotFoundError as exc:
            log(f"  ! {exc}")
            return 1

    cfg = load_yaml(CONFIG_PATH, {})
    if not cfg:
        log(f"缺少配置 {CONFIG_PATH}")
        return 1
    projects = cfg["projects"]
    llm = load_llm()
    rules, image_policy = _load_rules_and_policy()

    # D1：projects/ 下的新建项目也参与归档（只落本地、不推飞书）。
    # key 与 API 判定、archive.py 校验三处一致，都来自 engine.dynamic_projects。
    dynamic = _dp_dyn.dynamic_projects(ROOT, taken=set(projects))
    if dynamic:
        cfg["projects"] = {**projects, **dynamic}
        projects = cfg["projects"]
        rules.setdefault("projects", {}).update(_dp_dyn.keyword_rules(dynamic))
    project_labels = {k: v.get("label", k) for k, v in projects.items()}

    # 整轮归档串行化：并发上传 / 15 分钟定时扫描同时进来时排队，不互相抢飞书目录
    lock_fd = flock_file(".archive.lock", args.lock_timeout, "归档")
    if lock_fd is None:
        return 6

    items = _collect_items(args, cfg)

    try:
        manifest = _mf.load(MANIFEST_PATH)
    except _mf.ManifestCorrupt as exc:
        log(f"  ! {exc}")
        log("  ! 台账损坏，本次停止（先修复/恢复 state/manifest.yaml，不要当空台账继续）")
        return 1

    _prune_audit()

    processed = skipped = 0
    new_pending: list = []  # C-10：本次新转入待确认的文件，一并提醒
    ctx = {
        "cfg": cfg, "args": args, "llm": llm, "rules": rules,
        "image_policy": image_policy, "project_labels": project_labels,
        "min_conf": float(cfg.get("min_confidence", 0.7)),
        "manifest": manifest,
        "new_errors": [],  # M4：本次新产生的错误，收尾时一次性告警
        "open_error_files": _open_error_files(),
    }

    for it in items:
        kind, pending = _process_item(it, ctx)
        if kind == "skip":
            skipped += 1
        elif kind == "processed":
            processed += 1
            if pending:
                new_pending.append(pending)

    log(f"\n完成：处理 {processed}，跳过 {skipped}")

    # M4：有**新**错误就立刻告警；告警发不出去要以非零退出码暴露给 systemd
    alert_failed = False
    if ctx["new_errors"]:
        alert_failed = not _alert_errors(ctx["new_errors"], log=log)
    # C-10：转入待确认的文件同样要让人知道（不再只写一行日志）
    # 提醒发不出去不算本轮失败：文件已安全落到 _待确认，用户查 issues 也能看到
    if new_pending:
        _alert_pending(new_pending, log=log)

    if args.no_cognify or args.dry_run:
        funlock(lock_fd)
        return 3 if alert_failed else 0

    # 归档阶段结束，先放锁再对账：对账可能跑很久，不能把后面的上传全堵在这
    funlock(lock_fd)

    _reconcile_all(projects)
    return 3 if alert_failed else 0


if __name__ == "__main__":
    sys.exit(main())
