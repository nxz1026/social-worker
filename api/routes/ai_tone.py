"""去 AI 味检测与改写端点 v2：统一 /api/materials/ai-tone/*（支持 7 类文书与 .docx 原位改写）。"""
from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.deps import current_user, db, require_write
from engine import ai_tone as _ai_tone
from engine.feature_flags import is_ai_tone_enabled
from engine.llm_client import LLMError

logger = logging.getLogger(__name__)
router = APIRouter()

DOC_TYPE_DESC = "文书类型: plan | brief | summary | supervision | case_record | notice | report"


def _require_ai_tone_enabled() -> None:
    if not is_ai_tone_enabled():
        raise HTTPException(status_code=503, detail="说人话（去 AI 味）模块已关闭")


class DetectRequest(BaseModel):
    text: str = Field(..., description="待检测正文")
    doc_type: str = Field("summary", description=DOC_TYPE_DESC)
    use_decision: bool = Field(False, description="可选：开启决策模型二次过滤正则误报")


class RewriteRequest(BaseModel):
    text: str = Field(..., description="待改写正文")
    doc_type: str = Field("summary", description=DOC_TYPE_DESC)
    findings: list[dict] | None = Field(None, description="可选：指定命中的检测项")
    enforce_facts: bool = Field(True, description="是否开启事实零篡改护栏（默认开启）")


class MaterialDetectRequest(DetectRequest):
    project: str | None = Field(None, description="可选：项目名")
    activity: str | None = Field(None, description="可选：活动目录名")


class MaterialRewriteRequest(RewriteRequest):
    project: str | None = Field(None, description="可选：项目名")
    activity: str | None = Field(None, description="可选：活动目录名")


class MaterialRewriteDocxRequest(BaseModel):
    unit_id: str = Field("", description="v7 服务单元 ID")
    deliverable_key: str = Field("", description="交付物 key（如 brief / summary / plan）")
    doc_type: str = Field("summary", description=DOC_TYPE_DESC)
    enforce_facts: bool = Field(True, description="是否开启事实零篡改护栏")
    force: bool = Field(False, description="为 true 时允许覆盖 WPS 精修锁")


@router.post("/api/materials/ai-tone/detect")
def api_materials_ai_tone_detect(body: MaterialDetectRequest, _user=Depends(current_user)):
    if not is_ai_tone_enabled():
        raise HTTPException(status_code=503, detail="说人话（去 AI 味）模块已关闭")
    try:
        report = _ai_tone.detect_ai_tone(body.text, body.doc_type, use_decision=body.use_decision)
        report["project"] = body.project
        report["activity"] = body.activity
        return report
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.exception("materials ai-tone detect failed")
        raise HTTPException(status_code=500, detail="去 AI 味检测服务内部异常，请稍后重试") from exc


@router.post("/api/materials/ai-tone/rewrite")
def api_materials_ai_tone_rewrite(body: MaterialRewriteRequest, _user=Depends(require_write)):
    if not is_ai_tone_enabled():
        raise HTTPException(status_code=503, detail="说人话（去 AI 味）模块已关闭")
    try:
        res = _ai_tone.rewrite_ai_tone(
            body.text, body.doc_type, body.findings, enforce_facts=body.enforce_facts
        )
        res["project"] = body.project
        res["activity"] = body.activity
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMError as exc:
        logger.warning("materials ai-tone rewrite upstream LLM error: %s", exc)
        raise HTTPException(status_code=502, detail="上游模型调用失败，请稍后重试") from exc
    except RuntimeError as exc:
        logger.exception("materials ai-tone rewrite failed")
        raise HTTPException(status_code=500, detail="去 AI 味改写服务内部异常，请稍后重试") from exc


@router.post("/api/materials/ai-tone/rewrite-docx")
def api_materials_ai_tone_rewrite_docx(
    body: MaterialRewriteDocxRequest, user=Depends(require_write), conn=Depends(db)
):
    """对 v7 交付物 .docx 去 AI 味改写并写入新版本 blob（保留旧版本历史）。"""
    if not is_ai_tone_enabled():
        raise HTTPException(status_code=503, detail="说人话（去 AI 味）模块已关闭")
    from api.routes.v7_common import finish_v7_write, require_v7_unit, v7_blobs_root
    from engine.v7 import blob_store, repo as v7_repo

    uid = (body.unit_id or "").strip()
    dkey = (body.deliverable_key or "").strip()
    if not uid or not dkey:
        raise HTTPException(status_code=400, detail="请提供 v7 参数 unit_id 与 deliverable_key")
    _unit, proj = require_v7_unit(conn, user, uid, write=True)
    dlv = v7_repo.get_deliverable(conn, proj["id"], dkey, unit_id=uid)
    if not dlv or not dlv.get("current_asset_id"):
        raise HTTPException(status_code=404, detail=f"交付物不存在或尚未生成：{dkey}")
    asset = blob_store.get_asset(conn, dlv["current_asset_id"])
    if not asset:
        raise HTTPException(status_code=404, detail="交付物关联资产不存在")
    if dlv.get("source") == "wps_edited" and not body.force:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "WPS_LOCK_CONFLICT",
                "message": "当前交付物为 WPS 人工精修稿，为防误覆盖请显式传 force: true",
                "current_asset_id": asset["id"],
                "current_sha256": str(asset.get("sha256") or ""),
            },
        )
    orig_name = str(asset.get("orig_filename") or f"{dkey}.docx")
    if Path(orig_name).suffix.lower() != ".docx":
        raise HTTPException(status_code=400, detail="仅支持 .docx 交付物原位去 AI 味")
    src = blob_store.blob_abs_path(asset["blob_rel_path"], blobs_root=v7_blobs_root())
    if not src.is_file():
        raise HTTPException(status_code=404, detail="交付物物理文件缺失")

    fd, tmp_name = tempfile.mkstemp(prefix="sw-aitone-", suffix=".docx")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(src.read_bytes())
        res = _ai_tone.rewrite_docx_in_place(
            tmp_path, body.doc_type, backup=False, enforce_facts=body.enforce_facts
        )
        new_bytes = tmp_path.read_bytes()
        new_asset = blob_store.put_blob(
            conn,
            new_bytes,
            orig_filename=orig_name,
            project_id=proj["id"],
            unit_id=uid,
            media_kind="deliverable",
            mime_type=asset.get("mime_type") or "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            uploaded_by=str(user.get("username") or ""),
            blobs_root=v7_blobs_root(),
        )
        v7_repo.upsert_deliverable(
            conn,
            project_id=proj["id"],
            deliverable_key=dkey,
            unit_id=uid,
            current_asset_id=new_asset["id"],
            source=dlv.get("source") or "ai_draft",
        )
        finish_v7_write(
            conn,
            user,
            "ai_tone_rewrite_docx",
            project=proj["slug"],
            target=f"{uid}:{dkey}",
            detail={"asset_id": new_asset["id"], "force": bool(body.force)},
        )
        res["unit_id"] = uid
        res["deliverable_key"] = dkey
        res["asset_id"] = new_asset["id"]
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMError as exc:
        logger.warning("materials ai-tone rewrite-docx upstream LLM error: %s", exc)
        raise HTTPException(status_code=502, detail="上游模型调用失败，请稍后重试") from exc
    finally:
        tmp_path.unlink(missing_ok=True)
