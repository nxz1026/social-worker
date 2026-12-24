"""活动附件、上传下载、发票、照片、满意度端点。"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from fastapi import (APIRouter, Body, Depends, File, Form, HTTPException,
                     Request, UploadFile)
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from engine import caption as _caption
from engine import office_convert as _office
from engine import tidy as _tidy
from engine.common import atomic_write_bytes

from api.deps import current_user, db, require_write
from api.services.activity_files import (
    backup_file_before_overwrite,
    is_user_visible_entry,
    is_user_visible_name,
)
from api.shared import audit as _audit_mod
from api.shared.domain import (activity_meta_or_404, activity_sub_dir,
                               activity_upload_filename, activity_yaml_data,
                               project_year, template_suite_dir)
from api.shared.paths import safe_rel_path
from api.state import TZ, _root

router = APIRouter()

# 缩略图缓存目录：放 ROOT/state 下，不落进项目目录（缓存不该混进业务文件）
_THUMB_DIR = "thumbs"
_THUMB_WIDTH = 320


def _file_item(path: Path) -> dict:
    """文件/目录条目：name / size / mtime / is_dir。

    不再给 ``mirror`` 字段：docx 同名 md 骨架随 Obsidian 退役（2026-12-04）停用。
    """
    st = path.stat()
    item = {
        "name": path.name,
        "size": 0 if path.is_dir() else st.st_size,
        "mtime": datetime.fromtimestamp(st.st_mtime, TZ).isoformat(),
        "is_dir": path.is_dir(),
    }
    return item

def _count_files(directory: Path) -> int:
    """目录下（递归）用户可见文件数，跳过隐藏与内部文件（.trash / _llm / .md 等）。"""
    total = 0
    for p in directory.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(directory)
        if any(not is_user_visible_name(part, is_dir=True) for part in rel.parts[:-1]):
            continue
        if not is_user_visible_name(p.name, is_dir=False):
            continue
        total += 1
    return total


@router.get("/api/projects/{name}/activities/{dirname}/files")
def api_activity_files(name: str, dirname: str, sub: str = "",
                       user=Depends(current_user)):
    """列活动目录（或 sub 子目录）下的一级用户可见条目，按名称排序。"""
    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    base = safe_rel_path(act_dir, sub, allow_empty=True)
    if not base.is_dir():
        raise HTTPException(404, f"目录不存在：{sub}")
    return [_file_item(p) for p in sorted(base.iterdir(), key=lambda x: x.name)
            if is_user_visible_entry(p)]


def _check_activity_code_owner(name: str, act_dir: Path) -> None:
    """activity.yaml 有 code 时，编号前缀必须属于本项目。

    前缀 = CDYJR + 立项年 + 三位立项月（如花都 CDYJR2026005）。
    期望值优先取项目 yaml 的 code_rules；但实际数据里 yaml 的立项月可能与
    既有编号不一致（惠民 yaml 写 6、既有活动编号却是 CDYJR2026008），
    因此再并入「同项目其他活动」的既有前缀作为事实来源。
    两边都对不上，说明活动目录是从别的项目混进来的，直接 400。
    """
    from engine import activities as _activities
    from engine import coding as _coding
    from engine import projects as _projects

    code = str(activity_yaml_data(act_dir).get("code") or "").strip()
    if not code:
        return
    m = re.match(r"^([A-Za-z0-9]+)-[cC]-", code)
    if not m:
        raise HTTPException(400, f"activity.yaml 的 code 格式无法识别：{code}")
    actual = m.group(1).upper()

    expected: set[str] = set()
    month = _projects.project_meta(name).get("establish_month")
    try:
        proj_data = _projects.load_project(name)
    except Exception:
        proj_data = {}
    org_prefix = _coding.prefix_for_project(proj_data)
    if month:
        expected.add(f"{org_prefix}{project_year(name)}{int(month):03d}".upper())
    project_dir = Path(_projects.PROJECTS_ROOT) / name
    for other_name, other_dir in _activities.activity_dirs(project_dir).items():
        if other_name == act_dir.name:
            continue
        other_code = str(activity_yaml_data(other_dir).get("code") or "").strip()
        om = re.match(r"^([A-Za-z0-9]+)-[cC]-", other_code)
        if om:
            expected.add(om.group(1).upper())

    if not expected:
        # 项目没配立项月、也没有其他活动可参照，无从判断，不阻断
        return
    if actual not in expected:
        raise HTTPException(
            400, f"活动编号不属于本项目：期望前缀 {'/'.join(sorted(expected))}，"
                 f"实际 {actual}（{code}）")


def _activity_numbering_warning(act_dir: Path, filename: str) -> str:
    """文件名以 NN- 开头且对应核对项已 ok 时，返回重复提示（不阻断上传）。"""
    from engine import checks as _checks

    m = re.match(r"^(\d{2})-", filename)
    if not m:
        return ""
    prefix = m.group(1) + "-"
    names = [(item["no"], item["name"]) for item in _checks.CHECKLIST
             if prefix in (item.get("prefixes") or [item.get("prefix")])]
    if not names:
        return ""
    status = {it["no"]: it["status"] for it in _checks.check(act_dir).get("items") or []}
    hit = next((label for no, label in names if status.get(no) == "ok"), "")
    if not hit:
        return ""
    return f"核对项「{hit}」已齐，再上传 {prefix} 开头的文件会重复"


class MkdirRequest(BaseModel):
    """在活动目录下创建子目录的请求体。"""

    sub: str = Field(..., min_length=1, description="要创建的相对子目录路径，多级用 `/` 分隔")


@router.post("/api/projects/{name}/activities/{dirname}/mkdir")
def api_activity_mkdir(
    name: str, dirname: str,
    body: MkdirRequest,
    user=Depends(require_write),
    conn=Depends(db),
):
    """在活动目录下幂等创建子目录（支持多级 `/` 分隔）。返回 {ok, path, created}。"""
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    raw = str(body.sub or "").strip()
    if not raw:
        raise HTTPException(400, "子目录路径不能为空")
    # 预先判断是否已存在（仅用于返回 created 布尔值）
    pre_check = act_dir / raw
    existed = pre_check.is_dir()
    target_dir = activity_sub_dir(act_dir, raw, create=True)
    rel = target_dir.relative_to(act_dir.resolve()).as_posix()
    created = not existed
    if created:
        _audit_mod.audit(conn, user["id"], "create_activity_dir", project=name,
                         target=rel, detail={"activity": dirname})
    return {"ok": True, "path": rel, "created": created}


@router.post("/api/projects/{name}/activities/{dirname}/upload")
def api_activity_upload(
    name: str, dirname: str,
    file: UploadFile = File(...),
    sub: str = Form(""),            # 目标子目录（空 = 活动根）
    create_sub: bool = Form(False), # true 时若 sub 不存在则自动创建
    overwrite: bool = Form(False),  # true 时覆盖同名文件，并自动备份旧版至 .trash/
    auto_classify: bool = Form(False),  # true 且 sub 为空时，图片按语义自动归入对应编号目录
    expected_sha256: str = Form(""),    # 传入时若服务端现有文件 sha256 不一致，返回 409 防静默覆盖新版
    user=Depends(require_write),
    conn=Depends(db),
):
    """往活动目录上传文件。返回 {path, size, sha256, backup_path?, backup_reused?}。

    校验链：写权限 → 项目/活动目录存在 → 可选 auto_classify → sub 逐级存在 →
    文件名规范 → 编号归属 → 同名冲突/expected_sha256 校验（overwrite=true 自动防膨胀备份）→ 流式落盘并限大小。
    文件名以 NN- 开头且该核对项已齐时，仍返回 200，但附带 warning 提醒会重复。
    """
    from api.settings import SETTINGS

    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    filename = activity_upload_filename(file.filename or "")

    # 直接调用端点函数时 FastAPI 默认值可能是 FormInfo 对象（truthy），须显式收敛为 bool/str
    do_create_sub = create_sub if isinstance(create_sub, bool) else False
    do_overwrite = overwrite if isinstance(overwrite, bool) else False
    do_auto_classify = auto_classify if isinstance(auto_classify, bool) else False
    sub_str = sub if isinstance(sub, str) else ""
    expected_sha = expected_sha256.strip().lower() if isinstance(expected_sha256, str) else ""

    if do_auto_classify and not sub_str.strip():
        classified = _tidy.classify_upload_subdir(act_dir, filename)
        if classified:
            sub_str = classified
            do_create_sub = True

    target_dir = activity_sub_dir(act_dir, sub_str, create=do_create_sub)
    _check_activity_code_owner(name, act_dir)
    # 先按上传前的磁盘状态判断是否重复，落盘后该前缀必然已齐
    warning = _activity_numbering_warning(act_dir, filename)

    dest = target_dir / filename
    if dest.exists() and not do_overwrite:
        raise HTTPException(409, f"同名文件已存在：{filename}（请改名、先删除或传 overwrite=true）")

    if dest.exists() and do_overwrite and expected_sha:
        cur_sha = hashlib.sha256(dest.read_bytes()).hexdigest().lower()
        if cur_sha != expected_sha:
            raise HTTPException(
                409,
                "文件在服务端已被更新（可能由 AI 重新生成或他人修改），"
                "已暂停静默覆盖以防丢失新版，请刷新核对后再决定是否手动同步。",
            )

    max_mb = int(SETTINGS.upload.get("max_mb", 50))
    max_bytes = max_mb * 1024 * 1024
    digest = hashlib.sha256()
    size = 0
    backup_rel = ""
    backup_created = False

    if dest.exists() and do_overwrite:
        import os
        tmp_path = target_dir / f".{filename}.{os.getpid()}.upload.tmp"
        try:
            with open(tmp_path, "wb") as fh:
                while True:
                    chunk = file.file.read(1 << 20)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise HTTPException(413, f"文件超过 {max_mb} MB 限制")
                    digest.update(chunk)
                    fh.write(chunk)
            sha = digest.hexdigest()
            backup_rel, backup_created = backup_file_before_overwrite(
                act_dir, dest, new_sha256=sha
            )
            os.replace(tmp_path, dest)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    else:
        try:
            # "xb" 独占创建：并发同名上传时只有一个能成功，其余走 409
            with open(dest, "xb") as fh:
                while True:
                    chunk = file.file.read(1 << 20)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise HTTPException(413, f"文件超过 {max_mb} MB 限制")
                    digest.update(chunk)
                    fh.write(chunk)
        except FileExistsError:
            raise HTTPException(409, f"同名文件已存在：{filename}（请改名或先删除）")
        except HTTPException:
            dest.unlink(missing_ok=True)      # 超限 / 中断不留半截文件
            raise
        except Exception:
            dest.unlink(missing_ok=True)
            raise

    sha = digest.hexdigest()
    rel = dest.relative_to(act_dir.resolve()).as_posix()
    detail = {"activity": dirname, "size": size, "sha256": sha}
    if backup_rel:
        detail["backup_path"] = backup_rel
        detail["overwrite"] = True
        if not backup_created:
            detail["backup_reused"] = True
    _audit_mod.audit(conn, user["id"], "upload_activity_file", project=name,
                     target=rel, detail=detail)
    from api.shared.dashboard_svc import invalidate_dashboard_cache
    invalidate_dashboard_cache()
    out = {"path": rel, "size": size, "sha256": sha}
    if backup_rel:
        out["backup_path"] = backup_rel
        if not backup_created:
            out["backup_reused"] = True
    if warning:
        out["warning"] = warning
    return out


@router.get("/api/projects/{name}/activities/{dirname}/download")
def api_activity_download(name: str, dirname: str, path: str,
                          user=Depends(current_user)):
    """下载活动内文件。path 相对活动目录，越界 → 400。"""
    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    target = safe_rel_path(act_dir, path)
    if not target.is_file():
        raise HTTPException(404, f"文件不存在：{path}")
    media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media, filename=target.name)


class TidyActionItem(BaseModel):
    """单条文件整理动作（相对活动目录的路径）。"""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    from_: str = Field(..., alias="from", min_length=1, description="源路径（相对活动目录）")
    to: str = Field(..., min_length=1, description="目标路径（相对活动目录）")
    md_from: str | None = Field(default=None, description="可选：同名 .md 镜像源路径")
    md_to: str | None = Field(default=None, description="可选：同名 .md 镜像目标路径")
    item: int | str | None = Field(default=None, description="可选：对应归档清单编号")
    item_name: str | None = Field(default=None, description="可选：归档清单项名称")
    kind: str | None = Field(default=None, description="可选：file / dir")
    reason: str | None = Field(default=None, description="可选：归位/重命名原因")


class TidyApplyBody(BaseModel):
    """执行活动文件整理请求体；省略 actions 时服务端自动现算方案并执行。"""

    actions: list[TidyActionItem] | None = Field(
        default=None,
        description="待执行的移动/重命名动作列表；省略则自动现算方案",
    )


class TidyPlanResponse(BaseModel):
    """整理方案响应（只读预览）。"""

    actions: list[TidyActionItem] = Field(default_factory=list, description="建议执行的整理动作列表")
    skipped: list[dict] = Field(default_factory=list, description="跳过的条目及原因")
    dir: str = Field(..., description="活动目录名")


class TidyErrorItem(BaseModel):
    """单条执行失败记录。"""

    model_config = ConfigDict(populate_by_name=True)

    from_: str | None = Field(default=None, alias="from", description="失败条目源路径")
    error: str = Field(..., description="失败原因")


class TidyApplyResponse(BaseModel):
    """整理执行结果响应。"""

    moved: int = Field(..., description="成功移动/重命名的条目数")
    errors: list[TidyErrorItem] = Field(default_factory=list, description="失败条目列表")
    actions: list[TidyActionItem] = Field(default_factory=list, description="已执行的动作列表")


@router.get(
    "/api/projects/{name}/activities/{dirname}/tidy",
    response_model=TidyPlanResponse,
)
def api_activity_tidy_plan(name: str, dirname: str,
                           user=Depends(current_user)):
    """出整理方案：把放错位置/命名不规范的材料列出来该怎么归位。

    只读，不改文件；由 POST 执行。
    """
    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    return _tidy.plan(act_dir)


@router.post(
    "/api/projects/{name}/activities/{dirname}/tidy",
    response_model=TidyApplyResponse,
)
def api_activity_tidy_apply(name: str, dirname: str,
                            request: Request,
                            body: TidyApplyBody | None = None,
                            user=Depends(require_write), conn=Depends(db)):
    """执行整理：把材料搬到规范位置并改名。请求体 {"actions": [{"from": "...", "to": "..."}]}。

    不传 actions 就先现算一遍方案再执行。都只搬/改名，不改内容。
    """
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    if isinstance(body, TidyApplyBody):
        raw_actions = (
            [a.model_dump(by_alias=True, exclude_none=True) for a in body.actions]
            if body.actions is not None
            else None
        )
    elif isinstance(body, dict):
        raw_actions = body.get("actions")
    else:
        raw_actions = None

    if raw_actions is None:
        actions = _tidy.plan(act_dir)["actions"]
    elif not isinstance(raw_actions, list):
        raise HTTPException(400, "actions 必须是数组")
    else:
        actions = raw_actions
        act_root = act_dir.resolve()
        for idx, item in enumerate(actions):
            if not isinstance(item, dict):
                raise HTTPException(400, f"actions[{idx}] 必须是包含 from/to 字段的对象")
            src_rel = item.get("from")
            dst_rel = item.get("to")
            if not isinstance(src_rel, str) or not src_rel.strip() or not isinstance(dst_rel, str) or not dst_rel.strip():
                raise HTTPException(400, f"actions[{idx}] 缺少有效的 from 或 to 路径")
            try:
                src_p = (act_root / src_rel).resolve()
                dst_p = (act_root / dst_rel).resolve()
                src_p.relative_to(act_root)
                dst_p.relative_to(act_root)
            except ValueError:
                raise HTTPException(400, f"actions[{idx}] 路径不允许越出活动目录") from None
    if not actions:
        return {"moved": 0, "errors": [], "actions": []}
    result = _tidy.apply(act_dir, actions)
    _audit_mod.audit(conn, user["id"], "tidy_activity_files", project=name,
                     target=dirname,
                     detail={"moved": result["moved"],
                             "actions": [{"from": a.get("from"), "to": a.get("to")}
                                         for a in result["actions"]]},
                     ip=_audit_mod.client_ip(request))
    return result


@router.get("/api/projects/{name}/activities/{dirname}/preview")
def api_activity_preview(name: str, dirname: str, path: str,
                         user=Depends(current_user)):
    """预览活动内文件，返回浏览器能直接显示的内容。

    - pdf / 图片：原样返回
    - docx / xlsx / doc / xls 等：LibreOffice 转 PDF 后返回（版式 100% 保真）
    - 其他（压缩包等）：404 + 提示只能下载

    转好的 PDF 缓存到活动目录 .preview/，按 (mtime, size) 失效。
    """
    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    target = safe_rel_path(act_dir, path)
    if not target.is_file():
        raise HTTPException(404, f"文件不存在：{path}")

    suffix = target.suffix.lower()
    # 图片与 PDF 直接给浏览器
    if suffix == ".pdf":
        return FileResponse(target, media_type="application/pdf")
    if suffix in _office.DIRECT_EXTS:
        media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return FileResponse(target, media_type=media)
    # Office 转 PDF
    if suffix in _office.OFFICE_EXTS:
        cache = Path(act_dir) / _office.CACHE_DIR
        try:
            pdf = _office.to_pdf(target, cache)
        except _office.ConvertError as exc:
            raise HTTPException(415, f"{exc}；请下载后查看") from None
        _office.cleanup(cache)      # 顺手清旧缓存，不阻塞
        return FileResponse(pdf, media_type="application/pdf")
    raise HTTPException(415, "该格式不支持预览，请下载后查看")


@router.delete("/api/projects/{name}/activities/{dirname}/files")
def api_activity_delete_file(name: str, dirname: str, body: dict, request: Request,
                             user=Depends(require_write), conn=Depends(db)):
    """删除活动内文件：移到 <活动目录>/.trash/<时间戳>/ 下，不真删。"""
    from api.services.activity_files import ActivityFileError, soft_delete_file

    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    try:
        rel_path, trash_path = soft_delete_file(act_dir, body.get("path"))
    except ActivityFileError as exc:
        raise HTTPException(exc.status, exc.message) from None

    _audit_mod.audit(conn, user["id"], "delete_activity_file", project=name,
                     target=rel_path,
                     detail={"activity": dirname, "trash": trash_path},
                     ip=_audit_mod.client_ip(request))
    return {"ok": True, "path": rel_path, "trash": trash_path}


def _photo_thumb(path: Path) -> str:
    """生成/复用缩略图，返回 data URI；PIL 缺失或解码失败返回空串。

    照片原件动辄 4~5 MB，25 张就是 200 MB，不能直接塞进浏览器；
    这里按「路径 + mtime」做键缓存 320px 宽 JPEG，前端拿 data URI 直接显示。
    """
    try:
        from PIL import Image
    except ImportError:
        return ""

    try:
        stat = path.stat()
        key = hashlib.sha1(f"{path.resolve()}|{stat.st_mtime_ns}".encode()).hexdigest()
        target = _root() / "state" / _THUMB_DIR / f"{key}.jpg"
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(path) as img:
                img.thumbnail((_THUMB_WIDTH, _THUMB_WIDTH * 4))
                if img.mode != "RGB":
                    img = img.convert("RGB")
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=72)
                atomic_write_bytes(target, buf.getvalue())
        return "data:image/jpeg;base64," + base64.b64encode(
            target.read_bytes()).decode()
    except Exception:
        return ""            # 损坏图片 / 只读挂载都不该让整个列表 500


@router.post("/api/projects/{name}/activities/{dirname}/invoice/scan")
def api_invoice_scan(name: str, dirname: str, user=Depends(require_write)):
    """扫发票 + 三表校验，返回 engine.invoice.cross_check() 的结果。"""
    from engine import invoice as _invoice

    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    return _invoice.cross_check(act_dir)


@router.post("/api/projects/{name}/activities/{dirname}/invoice/report")
def api_invoice_report(name: str, dirname: str, body: dict,
                       user=Depends(require_write)):
    """生成发票明细表，返回 {path, count, total}。"""
    from engine import invoice as _invoice

    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)

    from engine import invoice_report as report

    items = _invoice.scan_invoices(act_dir)
    out_rel = str(body.get("output")
                  or f"{_invoice.INVOICE_SUBDIR}/{report.DETAIL_NAME}").strip()
    dst = safe_rel_path(act_dir, out_rel)
    if not dst.suffix:
        dst = dst.with_name(dst.name + ".xlsx")

    template = template_suite_dir(body.get("suite")) / "发票明细表.xlsx"
    if not template.is_file():
        raise HTTPException(400, f"发票明细表模板不存在：{template}")
    try:
        report.render_detail(items, dst, template)
    except FileNotFoundError as exc:
        raise HTTPException(400, str(exc))

    total = round(sum(item["amount"] for item in items
                      if item.get("amount") is not None), 2)
    return {"path": dst.relative_to(act_dir.resolve()).as_posix(),
            "count": len(items), "total": total}


@router.get("/api/projects/{name}/activities/{dirname}/photos")
def api_activity_photos(name: str, dirname: str,
                        sub: str = _caption.PHOTO_SUBDIR,
                        user=Depends(current_user)):
    """列照片：文件名 / 大小 / mtime / 缩略图 / 是否程序默认选中。

    缩略图是 data URI（认证只走 x-token header，`<img src>` 带不了 header）。
    """
    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    folder = safe_rel_path(act_dir, sub)
    if not folder.is_dir():
        return []

    default = {path.relative_to(folder).as_posix()
               for path in _caption.pick_photos(act_dir, sub)}
    files = [path for path in sorted(folder.rglob("*"))
             if path.is_file() and not path.name.startswith(".")
             and path.suffix.lower() in _caption.IMAGE_EXTS]
    # 单张 4~5 MB，逐张解码要 6 秒；4 线程压到 2 秒左右（PIL 解码会放 GIL）
    with ThreadPoolExecutor(max_workers=4) as pool:
        thumbs = list(pool.map(_photo_thumb, files))

    out: list[dict] = []
    for path, thumb in zip(files, thumbs):
        rel = path.relative_to(folder).as_posix()
        stat = path.stat()
        out.append({
            "name": rel,
            "size": stat.st_size,
            "mtime": datetime.fromtimestamp(stat.st_mtime, TZ).isoformat(),
            "picked": rel in default,
            "thumb": thumb,
        })
    return out


@router.post("/api/projects/{name}/activities/{dirname}/satisfaction/list")
def api_sat_list(name: str, dirname: str, user=Depends(require_write)):
    """扫 04-满意度调查表资料/ 下的问卷图片（.jpg/.jpeg/.png/.bmp/.webp），生成/更新 scores.json（保留已录分数）；无图片时返回 400。"""
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    from engine import satisfaction as _sat

    entries, _path = _sat.write_scores(act_dir)
    if not entries:
        raise HTTPException(
            400,
            "04-满意度调查表资料/ 下未找到问卷照片（支持 .jpg/.jpeg/.png/.bmp/.webp），"
            "请将问卷照片放入该目录后再扫描",
        )
    return entries


@router.get("/api/projects/{name}/activities/{dirname}/satisfaction")
def api_sat_get(name: str, dirname: str, user=Depends(current_user)):
    """读 scores.json；没有文件返回空列表。"""
    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    from engine import satisfaction as _sat

    return _sat.load_scores(act_dir)


@router.put("/api/projects/{name}/activities/{dirname}/satisfaction")
def api_sat_put(name: str, dirname: str, body: dict,
                user=Depends(require_write)):
    """写回 scores.json：body.scores = [{file, score, satisfied}]。"""
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)

    scores = body.get("scores")
    if not isinstance(scores, list):
        raise HTTPException(400, "scores 必须是数组")
    entries: list[dict] = []
    for item in scores:
        if not isinstance(item, dict):
            raise HTTPException(400, "scores 的每一项必须是对象")
        file = str(item.get("file") or "").strip()
        if not file:
            raise HTTPException(400, "每条分数都要有 file")
        score = item.get("score")
        if score is not None and (isinstance(score, bool)
                                  or not isinstance(score, (int, float))):
            raise HTTPException(400, f"分数必须是数字：{file}")
        flag = item.get("satisfied")
        entry = {"file": file, "score": score,
                 "satisfied": flag if isinstance(flag, bool) else None}
        # 保留可选的主观意见、逐题维度分与收获勾选，避免前端/API 回写时静默丢弃
        for opt_key in ("opinion", "dims", "gains"):
            if opt_key in item and item[opt_key] is not None:
                entry[opt_key] = item[opt_key]
        entries.append(entry)

    from engine import satisfaction as _sat

    path = _sat.scores_path(act_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 原子写：两个社工同时录分数时，直接 write_text 会互相截断出一个半截 json
    from engine import ylock as _ylock
    _ylock.atomic_write_text(
        path, json.dumps(entries, ensure_ascii=False, indent=2) + "\n")
    return {"ok": True, "count": len(entries),
            "path": path.relative_to(act_dir.resolve()).as_posix()}


@router.post("/api/projects/{name}/activities/{dirname}/satisfaction/fill")
def api_sat_fill(name: str, dirname: str,
                 body: dict | None = Body(default=None),
                 user=Depends(require_write)):
    """统计并填 05-满意度测评汇总表，返回统计结果 + 落盘路径。"""
    # body 允许为空：部分入口不带请求体直接点「生成汇总表」，以前这里
    # 引用不存在的名字 body，一点就 500。
    # 位置参数兜底：旧调用方与单测按 (name, dirname, user) 传，
    # 这时 body 位置收到的是 user 字典，user 位置拿到的是 Depends 占位。
    if isinstance(body, dict) and body.get("role") and not isinstance(user, dict):
        user, body = body, None
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)

    from engine import satisfaction as sat

    entries = sat.load_scores(act_dir)
    if not entries:
        raise HTTPException(400, "没有 scores.json，先点「扫描问卷」生成清单")
    stats = sat.summarize(entries)
    if not stats["份数"]:
        raise HTTPException(400, "一份分数都没录，无法统计")

    suite = body.get("suite") if isinstance(body, dict) else None
    template = template_suite_dir(suite) / "满意度测评汇总表.docx"
    if not template.is_file():
        raise HTTPException(400, f"满意度汇总表模板不存在：{template}")
    sat.SUMMARY_TEMPLATE = template

    dst = act_dir / sat.SUMMARY_NAME
    try:
        result = sat.render_summary(stats, sat._facts(act_dir), dst, entries=entries)
    except FileNotFoundError as exc:
        raise HTTPException(400, str(exc))

    return {**stats,
            "path": dst.relative_to(act_dir.resolve()).as_posix(),
            "filled": result["filled"], "missing": result["missing"],
            "明细": sat.detail_rows(entries)}


@router.get("/api/projects/{name}/activities/{dirname}/satisfaction/export-xlsx")
def api_sat_export_xlsx(name: str, dirname: str, user=Depends(current_user)):
    """导出满意度录分表 .xlsx（供 WPS 表格编辑后自动回传导入）。"""
    import io
    import urllib.parse
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from fastapi.responses import StreamingResponse
    from engine import satisfaction as _sat

    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    rows = _sat.load_scores(act_dir)
    if not rows:
        try:
            rows = _sat.list_survey_photos(act_dir)
        except Exception:
            rows = []

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "满意度录分"
    headers = ["文件名", "分数(0-100)", "三题满意(是/否)", "意见建议(选填)"]
    ws.append(headers)
    fill = PatternFill(start_color="E6F4F1", end_color="E6F4F1", fill_type="solid")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = Font(bold=True, color="0F766E")
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.freeze_panes = "A2"

    for entry in rows:
        sc = entry.get("score")
        sat_val = entry.get("satisfied")
        sat_str = "是" if sat_val is True else ("否" if sat_val is False else "")
        ws.append([
            str(entry.get("file") or ""),
            "" if sc is None else sc,
            sat_str,
            str(entry.get("opinion") or ""),
        ])

    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 18
    ws.column_dimensions["D"].width = 36

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    quoted = urllib.parse.quote(f"{dirname}-满意度录分.xlsx")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"},
    )


@router.post("/api/projects/{name}/activities/{dirname}/satisfaction/import-xlsx")
async def api_sat_import_xlsx(
    name: str,
    dirname: str,
    file: UploadFile = File(...),
    user=Depends(require_write),
):
    """导入 WPS 编辑后的满意度录分表 .xlsx，原子写回 scores.json 并返回汇总统计。"""
    import io
    import openpyxl
    from engine import satisfaction as _sat
    from engine import ylock as _ylock

    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "上传的表格文件为空")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    except Exception as exc:
        raise HTTPException(400, f"无法解析 Excel 文件：{exc}") from None

    ws = wb.active
    entries: list[dict] = []
    for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if idx == 1:
            continue
        if not row or not str(row[0] or "").strip():
            continue
        fname = str(row[0]).strip()
        raw_score = row[1] if len(row) > 1 else None
        score = None
        if raw_score is not None and str(raw_score).strip() != "":
            try:
                num = float(str(raw_score).strip())
                score = int(num) if num.is_integer() else num
            except ValueError:
                raise HTTPException(400, f"第 {idx} 行分数格式错误：{raw_score}") from None
        raw_sat = str(row[2] or "").strip().lower() if len(row) > 2 else ""
        if raw_sat in ("是", "true", "1", "y", "yes", "✓", "满意"):
            sat_flag: bool | None = True
        elif raw_sat in ("否", "false", "0", "n", "no", "不满意"):
            sat_flag = False
        elif score is not None:
            sat_flag = score >= 80
        else:
            sat_flag = None
        entry: dict = {"file": fname, "score": score, "satisfied": sat_flag}
        if len(row) > 3 and row[3] is not None and str(row[3]).strip():
            entry["opinion"] = str(row[3]).strip()
        entries.append(entry)

    path = _sat.scores_path(act_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    _ylock.atomic_write_text(path, json.dumps(entries, ensure_ascii=False, indent=2) + "\n")
    stats = _sat.summarize(entries) if entries else {"份数": 0, "总得分": 0, "平均分": 0, "满意率": "0%"}
    return {
        "ok": True,
        "count": len(entries),
        "stats": stats,
        "path": path.relative_to(act_dir.resolve()).as_posix(),
    }


@router.get("/api/projects/{name}/activities/{dirname}/trash")
def api_activity_trash_list(name: str, dirname: str,
                            user=Depends(current_user)):
    """列活动回收站：.trash/<时间戳>/<原相对路径> 下的所有文件。

    界面此前只说「已移入回收站，可在磁盘恢复」，普通用户没有入口（审计 PR-06）。
    """
    from api.services.activity_files import list_trash_entries

    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=False)
    return {"items": list_trash_entries(act_dir)}


@router.post("/api/projects/{name}/activities/{dirname}/trash/restore")
def api_activity_trash_restore(name: str, dirname: str, body: dict,
                               request: Request, user=Depends(require_write),
                               conn=Depends(db)):
    """从回收站恢复一个文件到原位置。

    body: {"trash": ".trash/20261121-120000/01-计划书.docx"}
    原位置已有同名文件时拒绝（返回 409），不静默覆盖。
    """
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    raw = str(body.get("trash") or "").strip()
    if not raw:
        raise HTTPException(400, "缺 trash 路径")
    src = safe_rel_path(act_dir, raw)
    base = (act_dir / ".trash").resolve()
    try:
        src.relative_to(base)
    except ValueError:
        raise HTTPException(400, "只能恢复 .trash 目录里的文件")
    if not src.is_file():
        raise HTTPException(404, f"回收站里没有该文件：{raw}")

    rel = src.relative_to(base)
    if len(rel.parts) < 2:
        raise HTTPException(400, "回收站路径格式不对")
    original = "/".join(rel.parts[1:])
    dest = safe_rel_path(act_dir, original)
    if dest.exists():
        raise HTTPException(409, f"原位置已有同名文件，请先改名或删除：{original}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))

    # 时间戳目录空了就顺手清掉，避免回收站里堆空壳
    stamp_dir = base / rel.parts[0]
    try:
        if stamp_dir.is_dir() and not any(stamp_dir.iterdir()):
            stamp_dir.rmdir()
    except OSError:
        pass

    _audit_mod.audit(conn, user["id"], "restore_activity_file", project=name,
                     target=original,
                     detail={"activity": dirname, "from_trash": raw},
                     ip=_audit_mod.client_ip(request))
    from api.shared.dashboard_svc import invalidate_dashboard_cache
    invalidate_dashboard_cache()
    return {"ok": True, "path": original}
