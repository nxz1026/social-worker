"""文档归档与检索端点。"""
from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

import status as status_mod

from api.settings import SETTINGS

from api.deps import (check_project, current_user, db,
                      require_admin, require_write, scopes_of)
from api.shared.audit import audit
from api.shared.domain import _flow, _load_manifest, check_api_upload_name
from api.shared.paths import normalize_rel
from api.state import (ALL_PROJECTS, COGNEE_BASE, PG_DSN, ROOT, SCRIPTS,
                       _COGNEE_CACHE, _COGNEE_TTL)

log = logging.getLogger(__name__)

# 以下三个辅助仍留在 app.py（_sw / search 域也在用），这里做函数内延迟 import：
# api.app 在 import 本模块时还没执行完，模块级 `from api.app import ...` 会循环。
def _legacy_project_name(value: str) -> str:
    from api.shared.domain import _legacy_project_name as _fn
    return _fn(value)


def _legacy_project_key(project: str) -> str:
    """中文项目名 → 归档脚本认的 key（huimin / huadu）。

    archive.py / scan-inbox.py 的 projects 字典只认 config/feishu-flow.yaml
    里定义的 key；API 传的是中文全名，直接传给脚本会 KeyError（E2E-2 实测）。
    这里按 project_aliases.yaml 的关键词做反查：项目名里命中哪组关键词，
    就归到那个 key。查不到时原样返回，脚本那边会走自己的兜底。
    """
    raw = str(project or "").strip()
    if not raw:
        return ""
    # D1：projects/ 下的新建项目先查动态规则（短 key 或目录名都能认）
    dyn = _dynamic_projects()
    if raw in dyn:
        return raw
    for key, meta in dyn.items():
        if str((meta or {}).get("label") or "") == raw:
            return key
    from api.shared.domain import _cached_project_aliases as _aliases
    try:
        aliases = _aliases() or {}
    except Exception as exc:
        log.debug("读取项目别名缓存失败: %s", exc)
        return raw

    # 先按项目全名前缀精确匹配：两个花都项目的**全名**本身就能区分
    # （花都社区激励资金项目 / 花都社区保障资金项目），比关键词更准。
    # 用 feishu-flow.yaml 里 label + 项目根名做对照。
    try:
        from api.state import SETTINGS as _S
        _cfgp = Path(_S.root) / "config" / "feishu-flow.yaml"
        flow = (yaml.safe_load(_cfgp.read_text(encoding="utf-8"))
                if _cfgp.is_file() else {}) or {}
        projs = (flow.get("projects") or {})
    except Exception as exc:
        log.warning("读取 feishu-flow.yaml 失败 (%s): %s", _cfgp, exc)
        projs = {}
    # label 形如「花都激励」「花都保障」「惠民」，项目全名形如
    # 「花都社区激励资金项目」。共同汉字前缀去掉后，剩下的特征词
    # （激励 / 保障 / 惠民）直接在全名里找。
    # 优先查显式全名映射（feishu-flow.yaml 中可配置 project_name 或 aliases 精确项），
    # 避免退化为脆弱的单字猜词。
    for key, meta in projs.items():
        if not isinstance(meta, dict):
            continue
        explicit = str(meta.get("project_name") or meta.get("name") or "").strip()
        if explicit and explicit == raw:
            return str(key)
    # 其次按 label 精确包含或特征词（至少 2 字，禁止单字误匹配）匹配
    label_hits: list[tuple[int, str]] = []
    for key, meta in projs.items():
        label = str((meta or {}).get("label") or "").strip()
        if not label:
            continue
        if label in raw:
            label_hits.append((len(label), str(key)))
            continue
        # 去掉共同前缀后，剩余特征词至少保留 2 个汉字才参与匹配
        core = label
        for ch in label:
            if ch in raw and len(core) > 2 and core[0] == ch:
                core = core[1:]
            else:
                break
        if len(core) >= 2 and core in raw:
            label_hits.append((len(core), str(key)))
    if label_hits:
        label_hits.sort(reverse=True)
        return label_hits[0][1]

    # 打分而非先到先得：两个「花都」项目共用「花都」这个泛词，
    # 谁排在前面谁通吃。改成「命中词越长、命中词越多，分越高」——
    # 具体词（矛盾纠纷 / 花小帮 / 微格 / 精服善治）自然压过泛词（花都）。
    best_key, best_score = None, 0
    for key, words in aliases.items():
        score = 0
        for w in (words or []):
            w = str(w or "")
            if w and w in raw:
                score += len(w)
        if score > best_score:
            best_key, best_score = str(key), score
    if best_key:
        return best_key
    # 关键词也认不出（中文项目名不在 aliases 里）→ 按「全名以 label 结尾」兜底，
    # 再不行才原样返回，交给 scan-inbox 的 find_project_key 归一。
    try:
        hits = [k for k, m in projs.items()
                if str((m or {}).get("label") or "") and raw.endswith(str(m.get("label")))]
    except Exception as exc:
        log.debug("按 label 兜底匹配项目失败 (%s): %s", raw, exc)
        hits = []
    return hits[0] if len(hits) == 1 else raw

def _entry_md_path(e: dict) -> Path | None:
    """台账条目的 md 路径；没有就返回 None。"""
    rel = normalize_rel(e.get("md") or e.get("md_path") or "", root=ROOT)
    return (ROOT / rel) if rel else None

def _manifest_entry(token: str) -> dict | None:
    e = (_load_manifest().get("files") or {}).get(token)
    return e if isinstance(e, dict) else None

def _cognee_key() -> str:
    p = ROOT / ".cognee-key"
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return ""

def _cognee_get(path: str, key: str, timeout: float = 6.0):
    req = urllib.request.Request(COGNEE_BASE + path, headers={"X-Api-Key": key})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))

_LABELS_CACHE: dict = {"mtime": None, "labels": {}}
_DYN_CACHE: dict = {"mtime": None, "projects": {}}


def _static_project_keys() -> set[str]:
    """config/feishu-flow.yaml 里手写的 key（不含动态项目）。"""
    p = ROOT / "config" / "feishu-flow.yaml"
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return set()
    return {str(k) for k in (data.get("projects") or {})}


def _dynamic_projects() -> dict:
    """projects/ 下的动态项目（key → {label, vault, folder:"", dynamic:True}）。"""
    try:
        mtime = (ROOT / "projects").stat().st_mtime
    except OSError:
        return {}
    if _DYN_CACHE["mtime"] == mtime:
        return _DYN_CACHE["projects"]
    from engine import dynamic_projects as _dp
    projs = _dp.dynamic_projects(ROOT, taken=_static_project_keys() | {"共享参考资料"})
    _DYN_CACHE.update(mtime=mtime, projects=projs)
    return projs


def _dynamic_labels() -> dict:
    return {k: str((v or {}).get("label") or k) for k, v in _dynamic_projects().items()}


def _project_name_of(value: str) -> str:
    """台账 key / 历史别名 → 中文项目名（动态项目也认）。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    return (_project_labels().get(raw) or _legacy_project_name(raw))

# 项目特征词：唯一标识一个项目的那个词。台账里的 key（huimin /
# huadu_baozhang / huadu_jili）和中文全名都靠它对齐。
PROJECT_FEATURES = {
    "huimin": "惠民",
    "huadu_baozhang": "保障",
    "huadu_jili": "激励",
    "共享参考资料": "共享",
}


def _project_labels() -> dict:
    """feishu-flow 的 key → label（huadu_baozhang → 花都保障），带 mtime 缓存。

    _flow() 读的是仓库根目录的副本（只有 key，没有 label），label 只写在
    config/feishu-flow.yaml，所以这里单独读。
    """
    p = ROOT / "config" / "feishu-flow.yaml"
    try:
        mtime = (p.stat().st_mtime, (ROOT / "projects").stat().st_mtime)
    except OSError:
        mtime = (0.0, 0.0)
    if _LABELS_CACHE["mtime"] == mtime:
        return _LABELS_CACHE["labels"]
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        log.warning("读取 feishu-flow.yaml 失败 (%s): %s", p, exc)
        data = {}
    labels = {str(k): str((v or {}).get("label") or "")
              for k, v in (data.get("projects") or {}).items()}
    # D1：动态项目也进 key→中文名表，_scope_project 才能把 key 和全名对齐
    labels.update(_dynamic_labels())
    _LABELS_CACHE.update(mtime=mtime, labels=labels)
    return labels


def _feat_from_name(name: str, table: dict) -> str:
    """中文项目全名 → 特征词：只从「长词优先」的固定表里认，剩下的才是特征词。

    例：「花都社区保障资金项目」去掉「社区保障资金项目」和「花都」→ 空，
    所以命中「保障」要靠 table 里已有特征词做包含判断；「惠民社区保障资金
    项目」同理命中「惠民」。
    """
    hits = [f for f in set(table.values()) if f and f in name]
    if len(hits) == 1:
        return hits[0]
    trimmed = name
    for word in ("社区保障资金项目", "社区激励资金项目", "保障资金项目",
                 "激励资金项目", "花都社区", "花都", "社区", "参考资料"):
        trimmed = trimmed.replace(word, "")
    return trimmed.strip("_- ")


def _scope_project(entry: dict, scopes: list[str]) -> str | None:
    """台账条目的项目名 → 命中 scopes 的那个名字；不命中返回 None。

    台账里 project 既可能是 feishu-flow 的 key（huimin / huadu_baozhang，
    scan-inbox 写），也可能是中文项目全名（API / 早期条目）。
    2026-12-02 反馈：按项目查花都文档总返回 0，就是这里只认全名导致。

    做法：两边都先换成特征词（huimin → 惠民，huadu_baozhang → 保障，
    「花都社区保障资金项目」→ 保障），特征词相等才算命中。
    """
    raw = str(entry.get("project") or "")
    if not raw:
        return None
    if raw in scopes:
        return raw
    table = dict(PROJECT_FEATURES)
    for key, label in _project_labels().items():
        # 新加的项目没登记特征词时，用 label 去掉「花都 / 社区」兜底
        if label:
            table.setdefault(key, label.replace("花都", "").replace("社区", ""))

    def _feat(name: str) -> str:
        return table.get(name) or _feat_from_name(name, table)

    raw_feat = _feat(raw)
    for sc in scopes:
        # 必须完全相等：只做子串会把「保障」对上「惠民社区保障资金项目」
        # （花都与惠民都叫「社区保障资金项目」，2026-12-02 踩过）
        if raw_feat and raw_feat == _feat(sc):
            return sc
    for sc in scopes:
        if raw != sc and raw in sc:
            return sc
    return None


def _dataset_for(project: str) -> str:
    try:
        cfg = yaml.safe_load((ROOT / "config" / "config.yaml").read_text(encoding="utf-8")) or {}
        return str((cfg.get("datasets") or {}).get(project, project))
    except Exception as exc:
        log.debug("读取 config.yaml datasets 失败 (%s): %s", project, exc)
        return project

def _dataset_entries(dataset: str) -> list[dict] | None:
    """Cognee 数据集条目；取不到返回 None（状态 unknown，不是「没索引」）。"""
    key = _cognee_key()
    if not key:
        return None
    now = time.time()
    cached = _COGNEE_CACHE.get(dataset)
    if cached and now - cached[0] < _COGNEE_TTL:
        return cached[1]
    try:
        datasets = _cognee_get("/api/v1/datasets", key)
        if not isinstance(datasets, list):
            return None
        ds = next((d for d in datasets
                   if isinstance(d, dict) and str(d.get("name")) == dataset), None)
        if not ds or not ds.get("id"):
            return None
        data = _cognee_get(f"/api/v1/datasets/{ds['id']}/data", key)
        if isinstance(data, dict):
            data = data.get("data") or data.get("items") or []
        if not isinstance(data, list):
            return None
        _COGNEE_CACHE[dataset] = (now, data)
        return data
    except Exception as exc:
        log.debug("查询 Cognee 数据集 %s 失败: %s", dataset, exc)
        return None

def _feishu_template() -> str:
    return status_mod.load_feishu_url_template(ROOT / "feishu-flow.yaml")

def _parse_archive_receipt(stdout: str) -> dict:
    """archive.py --json 在最后一行输出 `__RESULT__ {json}`。"""
    for line in reversed((stdout or "").splitlines()):
        if line.startswith("__RESULT__ "):
            try:
                data = json.loads(line[len("__RESULT__ "):])
                return data if isinstance(data, dict) else {}
            except ValueError:
                return {}
    return {}

def _archive_timeout() -> int:
    return int(SETTINGS.tasks["archive_timeout_seconds"])

def _scan_timeout() -> int:
    """archive.py 内部等 scan-inbox 的秒数，比外层短一点，让它先自己收尾。"""
    return max(30, _archive_timeout() - 15)

def run_archive(cmd: list[str], timeout: float) -> tuple[int | None, str, str, bool]:
    """跑 archive.py，返回 (returncode, stdout, stderr, timed_out)。

    刻意保留的进程组隔离边界（v4.1 Stage D）：
    超时要杀**整个进程组**——archive.py → scan-inbox.py → docling/pandoc
    是一条链，进程内直调无法在超时后强制回收孙子进程。
    """
    proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err, False
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(os.getpgid(proc.pid), sig)
            except OSError:
                pass
            try:
                out, err = proc.communicate(timeout=10)
                break
            except subprocess.TimeoutExpired:
                continue
        else:
            out, err = proc.communicate()
        return None, out, err, True

def _find_by_sha256(sha: str) -> tuple[str, dict] | None:
    """按内容 hash 找已归档条目（上传幂等用）。"""
    try:
        manifest = _load_manifest()
    except HTTPException:
        return None
    for tok, rec in (manifest.get("files") or {}).items():
        if (isinstance(rec, dict) and rec.get("sha256") == sha
                and rec.get("status") in {"done", "pending", "pending_review"}):
            return tok, rec
    return None


router = APIRouter()


# ---------- 文档 ----------
@router.get("/api/docs")
def list_docs(project: str = "", category: str = "", q: str = "",
              user=Depends(current_user)):
    scopes = scopes_of(user, project)
    if not scopes:
        return {"total": 0, "items": []}
    manifest = _load_manifest()
    out = []
    for token, e in (manifest.get("files") or {}).items():
        if not isinstance(e, dict) or e.get("status") == "deleted":
            continue
        if _scope_project(e, scopes) is None:
            continue
        if category and e.get("category") != category:
            continue
        if q and q.lower() not in (e.get("name") or "").lower():
            continue
        out.append({
            "token": token,
            "name": e.get("name"),
            "project": _project_name_of(e.get("project")),
            "project_key": e.get("project"),
            "category": e.get("category"),
            "md": e.get("md"),
            "original": e.get("original"),
            "status": e.get("status"),
            "archived_at": e.get("archived_at"),
            "detected_project": e.get("detected_project"),
        })
    return {"total": len(out), "items": out}

@router.get("/api/docs/health")
def docs_health(project: str = "", user=Depends(current_user)):
    """列表用的批量健康状态（source/md/feishu/index），按项目取一次 Cognee。"""
    scopes = scopes_of(user, project)
    if not scopes:
        return {"total": 0, "items": {}}
    manifest = _load_manifest()
    url_tpl = _feishu_template()
    entries_by_ds: dict[str, list[dict] | None] = {}
    for p in scopes:
        ds = _dataset_for(p)
        if ds not in entries_by_ds:
            entries_by_ds[ds] = _dataset_entries(ds)
    out: dict[str, dict] = {}
    for token, e in (manifest.get("files") or {}).items():
        if not isinstance(e, dict) or e.get("status") == "deleted":
            continue
        entry_project = _scope_project(e, scopes)
        if entry_project is None:
            continue
        ds = _dataset_for(entry_project)
        st = status_mod.doc_status(
            ROOT, token, e, entries_by_ds.get(ds), url_tpl,
            roster={},                 # 列表不显示关系，不必读名册
            include_relations=False,
        )
        out[token] = {
            "source": st["source"]["state"],
            "md": st["md"]["state"],
            "index": st["index"]["state"],
        }
    return {"total": len(out), "items": out}

@router.get("/api/docs/{token}")
def get_doc(token: str, user=Depends(current_user)):
    manifest = _load_manifest()
    e = (manifest.get("files") or {}).get(token)
    if not e:
        raise HTTPException(404, "文档不存在")
    if e.get("status") == "deleted":
        raise HTTPException(404, "文档已删除")
    check_project(user, _project_name_of(str(e.get("project") or "")))
    content = ""
    md_path = _entry_md_path(e)
    if md_path and md_path.is_file():
        content = md_path.read_text(encoding="utf-8")
    return {"token": token, "name": e.get("name"), "project": e.get("project"),
            "category": e.get("category"), "content": content,
            "original": e.get("original"),
            "detected_project": e.get("detected_project")}

@router.get("/api/docs/{token}/source")
def download_source(token: str, request: Request,
                    user=Depends(current_user), conn=Depends(db)):
    """下载原件。按项目鉴权，逐次写审计。"""
    e = _manifest_entry(token)
    if not e:
        raise HTTPException(404, "文档不存在")
    if e.get("status") == "deleted":
        raise HTTPException(404, "文档已删除")
    check_project(user, _project_name_of(str(e.get("project") or "")))
    rel = normalize_rel(str(e.get("original") or ""), root=ROOT)
    if not rel:
        raise HTTPException(404, "台账没有原件路径")
    path = (ROOT / rel).resolve()
    try:
        path.relative_to(ROOT.resolve())
    except ValueError:
        raise HTTPException(400, "原件路径越界")
    if not path.is_file():
        raise HTTPException(404, "原件不存在")
    audit(conn, user["id"], "download", e.get("project"), e.get("name"),
          {"path": rel}, request.client.host)
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media, filename=e.get("name") or path.name)

def _upload_check_project(user: dict, project: str) -> None:
    """上传的写权限判定：显式项目走 check_project，自动归属要求全项目可写。"""
    if project:
        # 上传属于写操作：readonly 项目必须拒绝
        check_project(user, project, write=True)
    else:
        # 2026-12-05 审计 P1-B：只比「项目名集合是否等于全部项目」不够——
        # 账号项目全都在、但其中一个是 readonly 时集合相等照样放行，自动归属
        # 会把文件写进只读项目。现在追加一条：存在只读项目就必须显式指定。
        _mixed = [n for n, a in (user.get("projects") or {}).items() if a != "write"]
        if set(user["projects"]) != set(ALL_PROJECTS) or _mixed:
            raise HTTPException(
                400, "请指定项目（project）：当前账号没有全部项目写权限，不能自动判定归属")


def _upload_check_category(category: str) -> str:
    """归一化并校验类别，返回去空白后的类别。"""
    category = (category or "").strip()
    categories = [str(c) for c in (_flow().get("categories") or [])]
    if category and categories and category not in categories:
        raise HTTPException(400, f"未知类别 {category}（可选：{'、'.join(categories)}）")
    return category


def _upload_check_filename(file: UploadFile) -> str:
    """取文件名并过命名护栏，返回文件名。"""
    filename = Path(file.filename or "upload.bin").name
    name_error = check_api_upload_name(filename)
    if name_error:
        raise HTTPException(400, name_error)
    return filename


def _upload_write_tmp(file: UploadFile, tmp_path: str, max_mb: int) -> tuple[int, str]:
    """流式落临时文件，返回 (字节数, sha256)。超限 413、空文件 400。"""
    max_bytes = max_mb * 1024 * 1024
    size = 0
    digest = hashlib.sha256()
    with open(tmp_path, "wb") as f:
        while True:
            chunk = file.file.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                raise HTTPException(413, f"文件超过 {max_mb} MB 限制")
            digest.update(chunk)
            f.write(chunk)
    if size == 0:
        raise HTTPException(400, "空文件")
    return size, digest.hexdigest()


def _upload_duplicate(user: dict, conn, request: Request, sha: str,
                      size: int) -> dict | None:
    """同内容已归档且调用方有权限 → 返回复用响应；否则 None。"""
    # 幂等：同一份内容已经归档过 → 直接回同一个 token，不产生第二份档案。
    # 但只能复用【调用方有权限的项目】里的记录：全台账按 sha256 找会命中
    # 其他项目的同名内容，原实现直接返回那条记录的 token/文件名/md 路径，
    # 等于跨项目元数据泄露（审计 I-04）。无权限就当作没命中，走正常归档。
    dup = _find_by_sha256(sha)
    if not dup:
        return None
    dup_token, rec = dup
    # 台账里的 project 可能是 feishu-flow 的 key（huimin / huadu_baozhang），
    # 而 scopes 是中文全名——直接比永远不命中，去重等于没开。统一交给
    # _scope_project 按特征词对齐（list_docs 一直是这么判的）。
    dup_project = _scope_project(rec, scopes_of(user, ""))
    if not dup_project:
        return None
    audit(conn, user["id"], "upload_duplicate", dup_project,
          rec.get("name"),
          {"sha256": sha, "token": dup_token, "size": size},
          request.client.host)
    return {"ok": True, "token": dup_token, "duplicate": True,
            "project": rec.get("project"), "category": rec.get("category"),
            "name": rec.get("name"), "status": rec.get("status"),
            "md": rec.get("md")}


def _upload_archive_cmd(tmp_path: str, project: str, category: str) -> list[str]:
    """拼 archive.py 命令行。"""
    cmd = ["python3", str(SCRIPTS / "archive.py"), "--file", tmp_path, "--json",
           "--no-cognify", "--only-self", "--scan-timeout", str(_scan_timeout())]
    if project:
        # 归档脚本只认 feishu-flow.yaml 的 key（huimin/huadu），传中文名会 KeyError
        cmd += ["--project", _legacy_project_key(project)]
    if category:
        cmd += ["--category", category]
    return cmd


def _upload_timeout_response(conn, user: dict, request: Request, project: str,
                             receipt: dict, token_hint: str, sha: str, size: int,
                             category: str) -> JSONResponse:
    """归档超时：写审计并返回 202 + 可查询 token。"""
    audit(conn, user["id"], "create", project or receipt.get("project"), token_hint,
          {"returncode": None, "timeout": True, "sha256": sha, "size": size,
           "category": category}, request.client.host)
    return JSONResponse(status_code=202, content={
        "ok": False, "accepted": True, "token": token_hint, "status": "unknown",
        "message": ("归档超时，已终止整个进程组。用该 token 查 "
                    "/api/docs/{token}；同一内容重复提交不会重复建档"),
    })


def _upload_audit_create(conn, user: dict, request: Request, project: str,
                         receipt: dict, filename: str, rc: int, size: int,
                         sha: str) -> None:
    """归档返回后写 create 审计。"""
    audit(conn, user["id"], "create", project or receipt.get("project"),
          receipt.get("token") or filename,
          {"returncode": rc, "size": size, "sha256": sha,
           "token": receipt.get("token"), "archived_project": receipt.get("project"),
           "category": receipt.get("category")},
          request.client.host)


def _upload_check_archived_project(user: dict, receipt: dict) -> None:
    """归档实际落到的项目必须可写，否则 403。"""
    archived_project = _project_name_of(str(receipt.get("project") or ""))
    # 2026-12-05 审计 P1-B：只拒「完全无权限」会放过 readonly 项目，
    # 归档完成后才发现权限不足。现在按写权限判定。
    if archived_project and user.get("role") != "admin":
        try:
            check_project(user, archived_project, write=True)
        except HTTPException:
            raise HTTPException(
                403, f"归档到只读或无权限项目 {archived_project}，请联系管理员处理") from None


@router.post("/api/docs")
def upload_doc(
    request: Request,
    file: UploadFile = File(...),
    project: str = Form(""),
    category: str = Form(""),
    user=Depends(require_write),
    conn=Depends(db),
):
    """上传一个文件并归档。

    同步返回（客户端要 token），但**不在上传链路里重建索引**：归档只做
    落 inbox → 分类 → 转 md → 写台账 → 飞书归档，索引交给 15 分钟一次的
    reconcile 定时器。以前每传 1 张都跑一次全库对账，HTTP 响应被拖到 200–600 秒。
    端点用普通 def：Starlette 会丢线程池，不会像 async def 里 subprocess.run 那样
    把事件循环占死。

    图片 / PDF 先过命名护栏（check_api_upload_name）：缺日期 / 项目名称 / 图片描述
    一律 400 拒收，让客户端自行 OCR + 规范命名，服务端不再替它 OCR/识图。
    """
    _upload_check_project(user, project)
    category = _upload_check_category(category)
    filename = _upload_check_filename(file)
    max_mb = int(SETTINGS.upload.get("max_mb", 50))
    tmpdir = tempfile.mkdtemp()
    tmp_path = os.path.join(tmpdir, filename)
    try:
        size, sha = _upload_write_tmp(file, tmp_path, max_mb)
        # 本地来源的台账 key 由内容 hash 决定，归档前就能算出来，超时也能给客户端一个可查的 token
        token_hint = f"local-{sha[:16]}"

        dup = _upload_duplicate(user, conn, request, sha, size)
        if dup is not None:
            return dup

        # 受理即写审计：之后无论超时、断连还是服务重启，都能查到「谁在什么时候传了什么」
        audit(conn, user["id"], "upload_accepted", project, filename,
              {"sha256": sha, "size": size, "token": token_hint, "category": category},
              request.client.host)

        rc, out, err, timed_out = run_archive(
            _upload_archive_cmd(tmp_path, project, category), _archive_timeout())
        receipt = _parse_archive_receipt(out)

        # rc=6 是 archive.py 自己等 scan-inbox 超时（它杀完进程组后返回），
        # 和外层超时是同一件事，都给 202 + 可查询的 token
        if timed_out or rc == 6:
            return _upload_timeout_response(conn, user, request, project, receipt,
                                            token_hint, sha, size, category)

        _upload_audit_create(conn, user, request, project, receipt, filename, rc, size, sha)
        if rc != 0:
            raise HTTPException(500, f"归档失败：{(out or err)[-300:]}")
        if not receipt.get("ok"):
            raise HTTPException(500, f"归档结果未通过校验：{(out or err)[-300:]}")

        _upload_check_archived_project(user, receipt)
        receipt["project"] = _project_name_of(receipt.get("project") or "")
        return {"ok": True, **receipt, "output": (out or "")[-800:]}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

def _save_manifest(manifest: dict) -> None:
    from engine.common import save_manifest
    from api.shared.domain import _root
    save_manifest(_root(), manifest)


def _vault_dir_for_project(proj_key: str) -> str:
    flow_projs = (_flow().get("projects") or {})
    if proj_key in flow_projs and isinstance(flow_projs[proj_key], dict):
        v = str(flow_projs[proj_key].get("vault") or "").strip()
        if v:
            return v
    dyn = _dynamic_projects()
    if proj_key in dyn and isinstance(dyn[proj_key], dict):
        v = str(dyn[proj_key].get("vault") or "").strip()
        if v:
            return v
    return f"vault-{proj_key}"


@router.patch("/api/docs/{token}")
def update_doc(token: str, body: dict, request: Request,
               user=Depends(require_write), conn=Depends(db)):
    manifest = _load_manifest()
    e = (manifest.get("files") or {}).get(token)
    if not e:
        raise HTTPException(404, "文档不存在")
    old_proj_key = str(e.get("project") or "")
    check_project(user, _project_name_of(old_proj_key), write=True)

    allowed_keys = {"content", "title", "summary", "category", "project"}
    if not any(k in body for k in allowed_keys):
        raise HTTPException(400, "至少提供一个可修改字段（content / title / summary / category / project）")

    manifest_dirty = False
    if "title" in body:
        if not isinstance(body["title"], str) or not body["title"].strip():
            raise HTTPException(400, "title 必须为非空字符串")
        e["title"] = body["title"].strip()
        manifest_dirty = True

    if "summary" in body:
        if not isinstance(body["summary"], str):
            raise HTTPException(400, "summary 必须为字符串")
        e["summary"] = body["summary"]
        manifest_dirty = True

    target_cat = str(e.get("category") or "")
    if "category" in body:
        if not isinstance(body["category"], str) or not body["category"].strip():
            raise HTTPException(400, "category 非法")
        target_cat = _upload_check_category(body["category"])

    target_proj_key = old_proj_key
    if "project" in body:
        if not isinstance(body["project"], str) or not body["project"].strip():
            raise HTTPException(400, "project 非法")
        proj_raw = body["project"].strip()
        proj_name = _project_name_of(proj_raw)
        cand_key = _legacy_project_key(proj_name)
        known = set((_flow().get("projects") or {}).keys()) | set(_dynamic_projects().keys())
        if cand_key not in known and proj_raw not in known:
            raise HTTPException(400, f"未知项目：{proj_raw}")
        target_proj_key = cand_key if cand_key in known else proj_raw
        check_project(user, _project_name_of(target_proj_key), write=True)

    md_path = _entry_md_path(e)
    if "content" in body:
        if not isinstance(body["content"], str):
            raise HTTPException(400, "content 必须为字符串")
        if not md_path or not md_path.is_file():
            raise HTTPException(400, "该文档无 md，无法修改")
        md_path.write_text(body["content"], encoding="utf-8")

    if target_cat != str(e.get("category") or "") or target_proj_key != old_proj_key:
        if md_path and md_path.is_file():
            vault_dir = _vault_dir_for_project(target_proj_key)
            new_md = ROOT / vault_dir / "md" / target_cat / md_path.name
            if new_md.resolve() != md_path.resolve():
                new_md.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(md_path), str(new_md))
                rel_md = new_md.relative_to(ROOT).as_posix()
                e["md"] = rel_md
                if "md_path" in e:
                    e["md_path"] = rel_md
        src_rel = normalize_rel(e.get("source") or e.get("path") or "", root=ROOT)
        if src_rel:
            src_path = ROOT / src_rel
            if src_path.is_file():
                new_src = ROOT / "sources" / "projects" / target_proj_key / target_cat / src_path.name
                if new_src.resolve() != src_path.resolve():
                    new_src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src_path), str(new_src))
                    rel_src = new_src.relative_to(ROOT).as_posix()
                    if "source" in e or not e.get("path"):
                        e["source"] = rel_src
                    if "path" in e:
                        e["path"] = rel_src
        e["category"] = target_cat
        e["project"] = target_proj_key
        manifest_dirty = True

    if manifest_dirty:
        _save_manifest(manifest)

    # 改内容后触发索引重建；失败不阻断保存，但要把结果告诉调用方（不再静默 pass）
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FutTimeout
    from engine import reconcile_ops as _reconcile_ops

    reconcile_rc, reconcile_note = 0, ""
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(_reconcile_ops.run_reconcile, PG_DSN, no_notify=True)
        rc, out = fut.result(timeout=int(SETTINGS.tasks["reconcile_timeout_seconds"]))
        reconcile_rc = int(rc)
        if reconcile_rc != 0:
            reconcile_note = (out or "")[-300:]
    except _FutTimeout:
        reconcile_rc = 124
        reconcile_note = "索引重建超时，15 分钟定时器会补"
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    audit(conn, user["id"], "update", e.get("project"), e.get("name"),
          {"md": e.get("md")}, request.client.host)
    return {"ok": True, "reconcile": {"returncode": reconcile_rc,
                                      "warning": reconcile_note}}

@router.delete("/api/docs/{token}")
def delete_doc(token: str, request: Request, user=Depends(require_admin),
               conn=Depends(db), purge: bool = False):
    """删除文档。默认 trash（下架，可恢复）；purge=true 连 sources 原件一起彻底删。"""
    manifest = _load_manifest()
    e = (manifest.get("files") or {}).get(token)
    if not e:
        raise HTTPException(404, "文档不存在")
    # 待确认条目 project 为空（不属于任何项目），admin 端点直接放行；
    # 否则 check_project("") 会因 admin 的 projects 不含空串而 403
    if e.get("project"):
        check_project(user, _project_name_of(str(e.get("project") or "")))
    mode = "purge" if purge else "trash"
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FutTimeout
    from engine import delete_ops as _delete_ops

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(_delete_ops.run_delete, token, mode=mode, yes=True)
        rc, out = fut.result(timeout=int(SETTINGS.tasks["delete_timeout_seconds"]))
    except _FutTimeout:
        raise HTTPException(504, "删除超时（后台可能仍在跑，请稍后查回收站）")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    audit(conn, user["id"], "delete", e.get("project"), e.get("name"),
          {"mode": mode, "returncode": int(rc)}, request.client.host)
    if rc != 0:
        raise HTTPException(500, f"删除失败：{(out or '')[-300:]}")
    return {"ok": True, "mode": mode, "output": (out or "")[-500:]}
