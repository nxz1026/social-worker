"""项目级端点（项目 CRUD、活动清单、核对、编号）。"""
from __future__ import annotations

from engine import ylock as _ylock

import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import yaml
from fastapi import (APIRouter, Depends, File, HTTPException, Query, Request,
                     UploadFile)

from api.deps import (current_user, db, project_access, require_admin,
                      require_write)
from api.shared import audit as _audit_mod
from api.shared.domain import (allocate_activity_code as _allocate_activity_code,
                               project_allowed, project_meta_or_404,
                               project_year)
from engine import activities as _activities
from engine import coding as _coding
from engine import markdown as _markdown_mod
from engine import project_checks as _project_checks
from engine import project_parse as _project_parse
from engine import projects as _projects

router = APIRouter()


# ---------- 项目 ----------

# 社区/村名从 funder（自主实施项目回退 executer）全称里取：
#   某省某市某区某街道A社区居民委员会 → A社区
#   某省某市某区某街道C社区村民委员会 → C社区
_COMMUNITY_WITH_TOWN_RE = re.compile(
    r"(?:街道|镇|乡)([\u4e00-\u9fa5]{2,6})(?:社区居民委员会|村村民委员会)"
)
_COMMUNITY_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,6})(?:社区居民委员会|村村民委员会)"
)


def project_community(item: dict) -> str:
    """项目所属社区/村（侧边栏分组用）。优先取 funder，自主实施项目回退 executer；取不到返回「未分组」。"""
    data = item.get("data") or {}
    parties = data.get("parties") or {}
    for role in ("funder", "executer"):
        raw = str((parties.get(role) or {}).get("name") or "").strip()
        if not raw:
            continue
        m = _COMMUNITY_WITH_TOWN_RE.search(raw) or _COMMUNITY_RE.search(raw)
        if m:
            return m.group(1)
    return "未分组"


@router.get("/api/projects")
def api_list_projects(user=Depends(current_user)):
    """列全部项目。admin 看到全部；editor/viewer 按授权项目过滤。

    每项额外带 community 字段（社区名），供侧边栏「项目 → 社区 → 项目」
    两级分组用（2026-11-23）。
    """
    items = []
    for p in _projects.list_projects():
        if not project_allowed(user, p):
            continue
        items.append({**p, "community": project_community(p)})
    return {"total": len(items), "items": items}


@router.get("/api/projects/{name}")
def api_get_project(name: str, user=Depends(current_user)):
    """单个项目主数据。没配置 yaml 的项目按 404 处理。"""
    item = next((p for p in _projects.list_projects() if p["name"] == name), None)
    if item is None or not item.get("has_config"):
        raise HTTPException(404, f"项目不存在：{name}")
    if not project_allowed(user, item):
        raise HTTPException(403, f"无项目 {name} 权限")
    return item


@router.get("/api/projects/{name}/activities")
def api_list_activities(name: str, user=Depends(current_user)):
    """活动清单：计划拆出来的 / 磁盘已有的 / 缺的 / 多出来的。"""
    try:
        data = _projects.load_project(name)
    except FileNotFoundError:
        raise HTTPException(404, f"项目不存在：{name}")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if user["role"] != "admin" and project_access(user, name) is None:
        raise HTTPException(403, f"无项目 {name} 权限")

    planned = _activities.plan_activities(data)
    existing = _activities.list_existing_activities(Path(_projects.PROJECTS_ROOT) / name)
    # 2026-12-07：按活动名（忽略序号）配对，与 split 的 match_existing 同口径。
    # 之前用全名比对，指标顺序一变（如安全隐患专项排查改成 6 期后）历史目录
    # 13-爱邻… 与计划 18-爱邻… 被当成两个活动：页面同时出现「18 未建目录」
    # 和「— 13 已入库」两行，其实只有一个活动。
    planned, missing, extra = _activities.pair_planned(planned, existing)
    return {
        "planned": planned,
        "existing": existing,
        "missing": missing,
        "extra": extra,
    }


@router.post("/api/projects")
def api_create_project(body: dict, request: Request,
                       user=Depends(require_admin), conn=Depends(db)):
    """建空项目：目录 + 方案/协议/报告/活动/其他 + 最小 yaml。

    body: {name, short, code_rules?}。目录已存在 → 409。
    short 唯一 / 合法性校验 2026-11-25 补上：short 同时是 Cognee 数据集名，
    两个项目用同一个 short 会把材料写进同一个数据集里。
    """
    require_admin(user)
    name = str(body.get("name") or "").strip()
    try:
        target = _projects._project_dir(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if target.exists():
        raise HTTPException(409, f"项目目录已存在：{name}")

    short = str(body.get("short") or name).strip() or name
    try:
        short = _projects.validate_short(short)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    conflict = _projects.find_short_conflict(short)
    if conflict:
        raise HTTPException(
            409, f"项目简称 {short} 已被项目「{conflict['name']}」占用（short={conflict['short']}），"
                 f"简称会用作目录名与知识库数据集名，必须唯一")

    rules = body.get("code_rules") or {}
    if not isinstance(rules, dict):
        raise HTTPException(400, "code_rules 必须是对象")

    try:
        target, yaml_path = _projects.create_project_skeleton(
            name, short, yaml_data={"project": {"short": short, "code_rules": rules}})
    except FileExistsError as exc:      # 并发建同名项目：mkdir 抢占失败也是 409
        raise HTTPException(409, str(exc))

    _audit_mod.audit(conn, user["id"], "create_project", target=name,
          detail={"short": short, "code_rules": rules}, ip=request.client.host)
    return {"ok": True, "name": name, "short": short,
            "path": str(target), "yaml": str(yaml_path)}


@router.put("/api/projects/{name}")
def api_update_project(name: str, body: dict, request: Request,
                       user=Depends(require_admin), conn=Depends(db)):
    """更新项目 yaml：body 是完整 yaml dict，原子写。

    用 safe_dump 整体覆盖，**不保留原文件注释与字段顺序**；
    需要留注释的改动请直接改磁盘上的 yaml。
    """
    require_admin(user)
    try:
        target = _projects._project_dir(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    yaml_path = _projects._yaml_in(target)
    if yaml_path is None:
        raise HTTPException(404, f"项目没有 yaml：{name}")
    if not isinstance(body, dict):
        raise HTTPException(400, "body 必须是 yaml 对象")

    text = yaml.safe_dump(body, allow_unicode=True, sort_keys=False)
    _ylock.atomic_write_text(yaml_path, text)

    _audit_mod.audit(conn, user["id"], "update_project", target=name,
          detail={"keys": sorted(body)}, ip=request.client.host)
    return {"ok": True, "name": name, "yaml": str(yaml_path)}


@router.delete("/api/projects/{name}")
def api_delete_project(name: str, request: Request, confirm: str = Query(""),
                       user=Depends(require_admin), conn=Depends(db)):
    """删除项目：整目录移到 <root>/.trash/projects/<项目名>-<时间戳>/。

    2026-12-07：Web 项目管理页需要删除入口。项目目录里是原件（计划书、
    协议、票据），不物理删除；`confirm` 必须等于项目名，防误删。
    恢复方式：把目录从 .trash 移回 projects/ 即可（yaml 一起搬走）。
    """
    require_admin(user)
    if confirm != name:
        raise HTTPException(400, "confirm 必须等于项目名（防误删）")
    try:
        target = _projects._project_dir(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not target.is_dir():
        raise HTTPException(404, f"项目不存在：{name}")

    trash = Path(_projects.PROJECTS_ROOT).parent / ".trash" / "projects"
    trash.mkdir(parents=True, exist_ok=True)
    dest = trash / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.move(str(target), str(dest))

    # 项目名不再出现在磁盘上：同名项目的授权记录留着无害（恢复后继续生效），
    # 但会话里的项目缓存由下次 /api/me 刷新。
    _audit_mod.audit(conn, user["id"], "delete_project", target=name,
                     detail={"moved_to": str(dest)}, ip=request.client.host)
    return {"ok": True, "name": name, "moved_to": str(dest)}


# ---------- 从项目书建项目 ----------

# 项目书允许的扩展名 → 转换函数（engine.markdown 里已有实现）
_DOC_EXTS = {
    ".docx": lambda p: _markdown_mod.docx_to_md(p),
    ".pdf": lambda p: _markdown_mod.pdf_to_md(p),
    ".md": lambda p: p.read_text(encoding="utf-8"),
}


def _max_upload_bytes() -> int:
    """上传上限：复用全局 upload.max_mb（与文档上传同一口径，默认 50MB）。"""
    from api.settings import SETTINGS
    return int(SETTINGS.upload.get("max_mb", 50)) * 1024 * 1024


def _read_upload_to_tmp(upload: "UploadFile", suffix: str) -> tuple[Path, int]:
    """把上传流写到临时文件，返回 (路径, 字节数)。超限抛 413、空文件抛 400。

    用流式读 + `xb` 独占创建：临时目录是 mkdtemp 独享的，不会与并发请求互覆盖。
    """
    tmpdir = Path(tempfile.mkdtemp(prefix="sw-fromdocx-"))
    name = Path(str(upload.filename or "项目书")).name
    path = tmpdir / name
    limit = _max_upload_bytes()
    size = 0
    try:
        with open(path, "xb") as fh:
            while True:
                chunk = upload.file.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"项目书超过 {limit // (1024 * 1024)} MB 限制")
                fh.write(chunk)
    except BaseException:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise
    if size == 0:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise HTTPException(400, "项目书是空文件")
    if not path.suffix.lower():
        path = path.with_suffix(suffix)
    return path, size


def _unique_project_name(base: str) -> str:
    """项目名重名时加序号：B社区微格 -> B社区微格（2）。只改目录名，不改项目书里的名字。"""
    root = Path(_projects.PROJECTS_ROOT)
    for n in (1, *range(2, 100)):
        cand = base if n == 1 else f"{base}（{n}）"
        if not _projects.find_short_conflict(cand) and not (root / cand).exists():
            return cand
    raise HTTPException(409, f"项目名 {base} 重名过多，请用 ?project_name= 指定目录名")


def _bootstrap_activities(name: str, yaml_data: dict, user, conn=None,
                          *, max_per_indicator: int = 1) -> list[dict]:
    """新项目建完目录后，按指标顺手建活动目录。

    用户 2026-11-25：「建项目时候就顺手建立活动目录」。

    每个指标先建 1 个活动（第一期），后续期数由调用方用
    POST .../activities/split 补 —— 因为 target 文本（「3期」「6次」
    「120人次」）是**服务量指标不是目录数**，按它拆会凭空多建
    （实测：B社区激励 11 个活动会被拆成 13 个）。

    max_per_indicator > 1 时按最少期数建，仅供将来扩用。
    编号写进每个活动的 activity.yaml（走 api_project_code）。
    """
    from datetime import datetime

    from api.state import TZ
    from engine import activities as _acts
    from engine import coding as _coding
    from engine import ylock as _ylock

    project_dir = Path(_projects.PROJECTS_ROOT) / name
    planned = _acts.plan_activities(yaml_data)
    if not planned:
        return []

    # 每个指标只取前 max_per_indicator 期
    by_indicator: dict[str, int] = {}
    keep: list[dict] = []
    for item in planned:
        nm = str(item.get("indicator_name") or "")
        used = by_indicator.get(nm, 0)
        if used >= max_per_indicator:
            continue
        by_indicator[nm] = used + 1
        keep.append(item)
    if not keep:
        return []

    def _code_maker(item: dict, _used: set[str]) -> str | None:
        month_day = _coding.activity_date(item.get("活动时间") or "")
        if not month_day:
            now = datetime.now(TZ)
            month_day = (now.month, now.day)
        try:
            return _allocate_activity_code(conn, name, act_month=month_day[0],
                                           act_day=month_day[1],
                                           activity=item.get("dirname") or "")
        except Exception:
            return None

    created = _acts.create_activity_dirs(project_dir, keep, code_maker=_code_maker)
    out: list[dict] = []
    act_root = project_dir / "活动"
    for dirname in created:
        y = act_root / dirname / "activity.yaml"
        code = ""
        if y.is_file():
            try:
                code = str((yaml.safe_load(y.read_text(encoding="utf-8")) or {}).get("code") or "")
            except Exception:
                code = ""
        out.append({"dirname": dirname, "code": code})
    return out


def _docx_receive(file: Optional[UploadFile]) -> tuple[str, Path, int]:
    """校验并收下项目书文件，返回 (扩展名, 临时路径, 字节数)。"""
    if file is None or not str(file.filename or "").strip():
        raise HTTPException(400, "必须上传项目书文件（.docx / .pdf / .md），字段名 file")
    suffix = Path(str(file.filename)).suffix.lower()
    if suffix not in _DOC_EXTS:
        raise HTTPException(400, f"项目书只支持 .docx / .pdf / .md，收到 {suffix or '（无扩展名）'}")
    tmp_path, size = _read_upload_to_tmp(file, suffix)
    return suffix, tmp_path, size


def _docx_parse(tmp_path: Path, suffix: str,
                project_name: str) -> tuple[dict, list, dict, str]:
    """转 Markdown → 抽字段 → 校验关键字段，返回 (data, warnings, parsed, orig_name)。"""
    try:
        md = _DOC_EXTS[suffix](tmp_path)
    except RuntimeError as exc:
        raise HTTPException(400, f"项目书转换失败：{exc}")
    try:
        data, warnings = _project_parse.markdown_to_project(md)
    except Exception as exc:                 # 解析器自身异常也要给可读原因
        raise HTTPException(400, f"项目书解析失败：{exc}")

    parsed = dict(data.pop("_parsed", {}) or {})
    orig_name = str(parsed.get("project_name") or "").strip()

    # 关键字段：一个都不能少，缺了就列出来让调用方补参数重试
    missing: list[str] = []
    if not orig_name and not str(project_name or "").strip():
        missing.append("project_name")
    if not parsed.get("funder"):
        missing.append("funder")
    if not parsed.get("executer"):
        missing.append("executer")
    if missing:
        raise HTTPException(400, {
            "message": "项目书里没解析到关键字段，补上后重试："
                       "、".join(missing),
            "missing": missing,
            "parsed": parsed,
            "warnings": warnings,
            "hint": {
                "project_name": "项目全名（会成为目录名）：?project_name=xxx",
                "funder": "立项单位缺失：换一份带「立项单位 / 立项社区」栏目的申报书",
                "executer": "申报单位缺失：换一份带「申报单位」栏目的申报书",
            },
        })
    return data, warnings, parsed, orig_name


def _docx_resolve_names(project_name: str, short: str,
                        orig_name: str) -> tuple[str, str]:
    """定目录名与 short：显式参数优先，校验合法性 / 唯一性。"""
    # 项目目录名：显式参数优先，否则取项目书名字，重名自动加序号
    name = str(project_name or "").strip() or _unique_project_name(orig_name)
    try:
        name = _projects._safe_name(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    # short：显式参数优先，否则用项目名；必须合法且全局唯一
    raw_short = str(short or "").strip() or name
    try:
        short_value = _projects.validate_short(raw_short)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    conflict = _projects.find_short_conflict(short_value)
    if conflict:
        raise HTTPException(409, {
            "message": f"项目简称 {short_value} 已被项目「{conflict['name']}」占用"
                       f"（其 short={conflict['short']}）。简称会用作目录名、"
                       f"Cognee 数据集名和 API 路径参数，必须唯一",
            "short": short_value,
            "conflict": conflict,
            "hint": "换一个简称重试：?short=新简称（≤40 字，不含 / \\ : * ? \" < > |）",
        })
    return name, short_value


def _docx_preview_response(name: str, short_value: str, data: dict, parsed: dict,
                           warnings: list, file: UploadFile) -> dict:
    """预演：把最终要写的 yaml 序列化出来返回，磁盘一个字节都不动。"""
    # 复用 engine 的同一个序列化函数：预览所见 = 确认后所写，不会两套格式。
    preview = _projects.dump_project_yaml(
        {**data, "project": {**data["project"], "short": short_value}})
    return {
        "ok": True, "dry_run": True, "project": name, "short": short_value,
        "dir": str(Path(_projects.PROJECTS_ROOT) / name),
        "yaml": str(Path(_projects.PROJECTS_ROOT) / name / f"{name}.yaml"),
        "doc": str(Path(_projects.PROJECTS_ROOT) / name / "方案" / Path(str(file.filename)).name),
        "parsed": parsed, "warnings": warnings, "yaml_preview": preview,
        "hint": "预演结果，未写盘；确认后再次调用（不带 dry_run）才会建项目",
    }


def _docx_create_skeleton(name: str, short_value: str,
                          data: dict) -> tuple[Path, Path]:
    """建项目目录骨架 + 写 yaml，返回 (项目目录, yaml 路径)。"""
    try:
        return _projects.create_project_skeleton(name, short_value, yaml_data=data)
    except FileExistsError as exc:
        raise HTTPException(409, f"{exc}（可传 ?project_name=其他名字）")


def _docx_bootstrap(name: str, data: dict, user: dict,
                    warnings: list, conn=None) -> list[dict]:
    """顺手建活动目录（每个指标先建 1 期）；失败只记 warning。"""
    try:
        return _bootstrap_activities(name, data, user, conn=conn)
    except Exception as exc:          # 建活动失败不该让整个建项目回滚
        warnings.append(f"活动目录未能自动创建：{exc}")
        return []


def _docx_place_source(target: Path, tmp_path: Path, file: UploadFile) -> Path:
    """项目书原件进 方案/：文件名保持原样，重名不覆盖。"""
    doc_dir = target / "方案"
    dest = doc_dir / Path(str(file.filename)).name
    if dest.exists():
        raise HTTPException(409, f"方案/ 下已有同名文件：{dest.name}")
    shutil.move(str(tmp_path), str(dest))
    return dest


def _docx_audit(conn, user: dict, request: Request, name: str, short_value: str,
                dest: Path, size: int, warnings: list) -> None:
    """建项目成功后写审计。"""
    if conn is not None:
        _audit_mod.audit(conn, user["id"], "create_project_from_docx", target=name,
                         detail={"short": short_value, "source_doc": dest.name,
                                 "size": size, "warnings": len(warnings)},
                         ip=request.client.host)


def _docx_grant_creator(conn, user: dict, name: str) -> None:
    """建项目的人（非 admin）自动获得该项目 write。

    2026-12-09：from-docx 从 admin 专属放开给 editor 后新增。不自动授权的话，
    editor 建完项目立刻 403 —— 自己建的东西自己看不见，只能等管理员勾权限。
    失败只吞掉（conn 为 None 的直调用测试、表结构异常），不阻断建项目。
    """
    if user.get("role") == "admin" or conn is None:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO user_projects(user_id, project, access) "
                "VALUES(%s, %s, 'write') "
                "ON CONFLICT (user_id, project) DO UPDATE SET access = 'write'",
                (user["id"], name))
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception as exc:
            import logging; logging.getLogger(__name__).warning("ignored error: %s", exc)


def _docx_result(name: str, short_value: str, target: Path, yaml_path: Path,
                 dest: Path, parsed: dict, warnings: list,
                 bootstrapped: list[dict], result: dict) -> dict:
    """组装建项目成功响应。"""
    hint = ""
    if not result.get("indicators"):
        hint = ("项目书里没有可识别的量化指标表，indicators 为空："
                "「按指标建目录」会返回空清单，活动目录请手工建，"
                "建完用 PATCH /api/projects/{name}/activities/{a}/code 补编号")
    return {
        "ok": True,
        "project": name,
        "short": short_value,
        "dir": str(target),
        "yaml": str(yaml_path),
        "doc": str(dest),
        "parsed": parsed,
        "warnings": warnings,
        "yaml_preview": yaml_path.read_text(encoding="utf-8"),
        # 建项目时顺手建的活动目录（每个指标 1 期）
        "activities": bootstrapped,
        "activity_count": len(bootstrapped),
        "hint": hint,
        "permissions": {
            "note": ("创建者已自动获得该项目 write；其余账号需在 "
                     "用户管理（#/admin/users）里授权"),
            "audit_url": f"/api/projects/{quote(name)}/permissions-audit",
        },
    }


@router.post("/api/projects/from-docx")
def api_create_project_from_docx(
    request: Request,
    file: Optional[UploadFile] = File(None),
    project_name: str = Query(""),
    short: str = Query(""),
    preview_only: bool = Query(False, alias="dry_run"),
    user=Depends(require_write),
    conn=Depends(db),
):
    """**必须上传项目书**，按项目书建项目目录 + 项目 yaml。

    流程：收文件 → 转 Markdown → 正则抽字段 → 校验 short → 建目录骨架 → 写 yaml。

    权限（2026-12-09 起）：**editor/admin 即可**，Web 会话与 API Key 都认
    （只读 Key 仍拦）。建完项目创建者自动获得该项目 write —— 以前是 admin
    专属端点，非 admin 建完项目自己也看不见，等于白建。

    参数（query string）：
      file          必填，.docx / .pdf / .md
      project_name  可选，覆盖解析出的项目名称（= 目录名）
      short         可选，项目简称（目录名 / Cognee 数据集名 / API 路径参数）；
                    不传时用 project_name；二者都缺 → 400
      dry_run       可选，true = **只解析不落盘**（Web 新建项目弹窗的预览用）。
                    同样做全部校验（简称合法性 / 唯一性 / 关键字段），
                    只是最后不建目录、不写 yaml。预览结果里带 yaml_preview。

    解析不到关键字段（项目名称 / 立项单位 / 申报单位）→ 400，detail.missing
    列出缺哪几个，带上对应 query 参数重试即可。其它字段解析不到一律留空，
    在返回的 warnings 里逐条说明 —— **不编造数据**。

    重复简称 → 409（short 是数据集名，两个项目共用一个会把材料混在一起）。
    """
    # 依赖里已经跑过 require_write；这里再调一次，让「直接调用端点函数」的
    # 测试与调用方也走同一道判定（与 api_create_project 的写法一致）。
    require_write(user)
    # preview_only 的默认值是 Query(False)；绕开 FastAPI 直接调函数时拿到的是
    # Query 对象本身（真值），会静默走进预演分支、项目根本不落盘。
    # 强制归一成 bool：只有字面 true 才算预演。
    preview_only = preview_only is True

    suffix, tmp_path, size = _docx_receive(file)
    try:
        data, warnings, parsed, orig_name = _docx_parse(tmp_path, suffix, project_name)
        name, short_value = _docx_resolve_names(project_name, short, orig_name)

        if preview_only:
            return _docx_preview_response(name, short_value, data, parsed, warnings, file)

        target, yaml_path = _docx_create_skeleton(name, short_value, data)
        bootstrapped = _docx_bootstrap(name, data, user, warnings, conn=conn)
        dest = _docx_place_source(target, tmp_path, file)
        _docx_grant_creator(conn, user, name)

        result = _projects.load_project(name)
        _docx_audit(conn, user, request, name, short_value, dest, size, warnings)
    finally:
        # 临时目录必然清理：成功时文件已 move 走，失败时残留一并删掉
        shutil.rmtree(tmp_path.parent, ignore_errors=True)

    return _docx_result(name, short_value, target, yaml_path, dest, parsed, warnings,
                        bootstrapped, result)


@router.get("/api/projects/{name}/permissions-audit")
def api_project_permissions_audit(name: str, user=Depends(require_admin),
                                  conn=Depends(db)):
    """建完项目后的授权缺口清单：谁还没有这个项目的读写权限。

    新建项目后 user_projects 里不会有任何记录，非 admin 账号一律看不到它。
    管理员需要一份「该去哪里授什么权」的清单，所以这里直接按 users 表
    × user_projects 表算，而不是只回一个空数组。
    """
    meta = project_meta_or_404(name)
    short_value = str(meta.get("short") or name)

    with conn.cursor() as cur:
        cur.execute("SELECT id, username, real_name, role, enabled FROM users ORDER BY id")
        users = cur.fetchall()
        cur.execute("SELECT user_id, project, access FROM user_projects")
        grants = cur.fetchall()

    # 授权键可能是目录名，也可能写的是 short，两种都认（与 deps.project_access 同口径）
    keys = {name, short_value}
    by_user: dict[int, set[str]] = {}
    for uid, project, access in grants:
        if str(project) in keys:
            by_user.setdefault(int(uid), set()).add(str(access or "write"))

    without: list[dict] = []
    with_access: list[dict] = []
    for uid, username, real_name, role, enabled in users:
        item = {"id": int(uid), "username": username,
                "real_name": real_name or "", "role": role,
                "enabled": bool(enabled)}
        if role == "admin":
            # admin 靠角色恒有全部权限，不需要 user_projects 记录
            with_access.append({**item, "access": "write", "via": "role"})
            continue
        hit = by_user.get(int(uid))
        if hit:
            with_access.append({**item,
                                "access": "write" if "write" in hit else "readonly",
                                "via": "user_projects"})
        else:
            without.append(item)

    return {
        "project": name,
        "short": short_value,
        "users_without_access": without,
        "users_with_access": with_access,
        "hint": (
            f"共 {len(without)} 个非 admin 账号没有任何「{short_value}」权限；"
            "去 用户管理（#/admin/users）→ 编辑该用户 → 项目权限选「只读」或「读写」保存，"
            "保存后该用户 GET /api/me 的 projects 立即出现该项目"
        ) if without else "所有账号都已有该项目权限（admin 按角色恒有）",
    }


# ---------- 核对 / 编号 ----------

@router.get("/api/projects/{name}/check")
def api_check_project(name: str, user=Depends(current_user)):
    """项目级 19 项核对：依据《项目管理目录.docx》，扫四个资料子目录。"""
    meta = project_meta_or_404(name)
    if not project_allowed(user, meta):
        raise HTTPException(403, f"无项目 {name} 权限")
    return _project_checks.check_project(Path(_projects.PROJECTS_ROOT) / name)


@router.get("/api/projects/{name}/code")
def api_project_code(name: str, act_month: int, act_day: int,
                     serial: int = 0, user=Depends(current_user),
                     conn=Depends(db)):
    """生成一个项目编号。

    格式：{机构前缀}{立项年}{立项月:03d}-C-{活动月:02d}{活动日:02d}{流水:03d}（前缀见 engine/coding.py）。
    serial=0 表示从**全机构号池**取当天下一个流水（跨项目连续，见
    api/code_pool.py）；这里只算不占号，真分配走 allocate_activity_code。
    """
    meta = project_meta_or_404(name)
    if not project_allowed(user, meta):
        raise HTTPException(403, f"无项目 {name} 权限")
    establish_month = meta["establish_month"]
    if not establish_month:
        raise HTTPException(400, "项目没有配置 code_rules.establish_month")
    year = project_year(name)
    if not serial:
        from api import code_pool as _code_pool

        serial = _code_pool.next_serial(conn, year=year,
                                        act_month=act_month, act_day=act_day)
    try:
        code = _coding.make_code(year=year, establish_month=establish_month,
                                 act_month=act_month, act_day=act_day,
                                 serial=serial)
        parsed = _coding.parse_code(code)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"code": code, "parsed": parsed}


def _build_self_assessment_md(name: str, proj_data: dict, proj_check: dict | None,
                              act_rows: list[dict]) -> str:
    """生成《项目材料完备度自评报告.md》，随验收包一并打包交付。"""
    from datetime import datetime
    from api.state import TZ

    p_sec = proj_data.get("project") if isinstance(proj_data.get("project"), dict) else {}
    parties = proj_data.get("parties") if isinstance(proj_data.get("parties"), dict) else {}
    budget = proj_data.get("budget") if isinstance(proj_data.get("budget"), dict) else {}
    period = p_sec.get("period") if isinstance(p_sec.get("period"), dict) else {}

    total_acts = len(act_rows)
    done_acts = sum(1 for r in act_rows if r["complete"])
    approved_acts = sum(1 for r in act_rows if r["workflow"] == "approved")
    pct = round(done_acts / total_acts * 100) if total_acts else 0

    lines = [
        f"# {p_sec.get('name') or name} · 项目材料完备度自评报告",
        "",
        f"- **生成时间**：{datetime.now(TZ).strftime('%Y-%m-%d %H:%M')}",
        f"- **执行机构**：{(parties.get('executer') or {}).get('name') or '—'}",
        f"- **立项方/社区**：{(parties.get('funder') or {}).get('name') or '—'}",
        f"- **项目周期**：{period.get('start') or '—'} ～ {period.get('end') or '—'}",
        f"- **预算总额**：{budget.get('total') if budget.get('total') is not None else '—'}",
        f"- **活动完备概览**：共 {total_acts} 场活动，材料齐备 **{done_acts}** 场（{pct}%），督导审阅通过 **{approved_acts}** 场",
        "",
    ]
    if proj_check:
        lines += [
            "## 一、项目级 19 项管理材料核对",
            "",
            f"- 已齐：{proj_check.get('ok_count', 0)} · 待补：{proj_check.get('partial_count', 0)} · 缺失：{proj_check.get('missing_count', 0)}",
            "",
        ]
        p_items = proj_check.get("items") or []
        if p_items:
            st_label = {"ok": "✓ 已齐", "partial": "◐ 待补", "missing": "✗ 缺失", "na": "— 不适用"}
            lines += [
                "| 序号 | 项目管理材料项 | 状态 | 核对说明 |",
                "|---|---|---|---|",
            ]
            for it in p_items:
                st_txt = st_label.get(str(it.get("status") or ""), str(it.get("status") or ""))
                detail = str(it.get("detail") or "—").replace("|", "\\|").replace("\n", " ")
                lines.append(f"| {it.get('no', '')} | {it.get('name', '')} | {st_txt} | {detail} |")
            lines.append("")
    lines += [
        "## 二、活动级 15 项归档明细",
        "",
        "| 活动目录 | 编号 | 已齐/适用 | 完备状态 | 督导审阅 | 缺失/待补项 |",
        "|---|---|---|---|---|---|",
    ]
    for r in act_rows:
        miss_str = "、".join(r["missing_names"][:5]) or "无"
        if len(r["missing_names"]) > 5:
            miss_str += f" 等 {len(r['missing_names'])} 项"
        lines.append(
            f"| {r['dirname']} | {r['code'] or '—'} | {r['ok_count']}/{r['applicable']} "
            f"| {'已齐' if r['complete'] else '待补'} | {r['workflow']} | {miss_str} |"
        )
    lines.append("")
    return "\n".join(lines)


@router.get("/api/projects/{name}/export-pack")
def api_export_project_pack(name: str, user=Depends(current_user)):
    """整项目评估验收包 ZIP 流式下载（内含自动生成的《00-项目材料完备度自评报告.md》）。"""
    import io
    import os
    import urllib.parse
    import zipfile
    from datetime import datetime
    from fastapi.responses import StreamingResponse
    from api.shared.domain import activity_yaml_data
    from engine import checks as _checks
    from engine import project_checks as _pchecks

    meta = project_meta_or_404(name)
    if not project_allowed(user, meta):
        raise HTTPException(403, f"无项目 {name} 权限")

    proj_dir = Path(_projects.PROJECTS_ROOT) / meta["name"]
    proj_data = _projects.load_project(meta["name"]) or {}
    try:
        proj_check = _pchecks.check_project(proj_dir)
    except Exception:
        proj_check = None

    act_rows: list[dict] = []
    act_root = proj_dir / "活动"
    if act_root.is_dir():
        for act_dir in sorted(p for p in act_root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            act_data = activity_yaml_data(act_dir)
            wf = act_data.get("workflow") if isinstance(act_data.get("workflow"), dict) else {}
            try:
                chk = _checks.merge_review_status(_checks.check(act_dir), _checks.read_reviews(act_dir))
            except Exception:
                chk = {"items": [], "ok_count": 0, "partial_count": 0, "missing_count": 0, "complete": False}
            applicable = (chk.get("ok_count") or 0) + (chk.get("partial_count") or 0) + (chk.get("missing_count") or 0)
            miss_names = [
                f"{it['no']}.{it['name']}" for it in (chk.get("items") or [])
                if it.get("status") in ("missing", "partial")
            ]
            act_rows.append({
                "dirname": act_dir.name,
                "code": str(act_data.get("code") or ""),
                "ok_count": chk.get("ok_count") or 0,
                "applicable": applicable,
                "complete": bool(chk.get("complete")),
                "workflow": str(wf.get("stage") or "draft"),
                "missing_names": miss_names,
            })

    report_md = _build_self_assessment_md(meta["name"], proj_data, proj_check, act_rows)

    buf = io.BytesIO()
    skip_dirs = {".trash", ".preview", "_llm", "__pycache__", ".git"}
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("00-项目材料完备度自评报告.md", report_md.encode("utf-8"))
        for root_p, dirs, files in os.walk(proj_dir):
            dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.startswith("."))
            for fname in sorted(files):
                if fname.startswith((".", "~")) or fname.endswith((".tmp", ".swp")):
                    continue
                fpath = Path(root_p) / fname
                if not fpath.is_file():
                    continue
                arcname = fpath.relative_to(proj_dir).as_posix()
                zf.write(fpath, arcname=arcname)
    buf.seek(0)
    date_str = datetime.now().strftime("%Y%m%d")
    dl_name = f"{meta['short']}-验收包-{date_str}.zip"
    quoted = urllib.parse.quote(dl_name)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"},
    )
