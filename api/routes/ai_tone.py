"""去 AI 味检测与改写端点：单点 API（服务台管理界面）+ 工作台封装 API（客户端）。"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.deps import current_user, require_admin, require_write
from engine import ai_tone as _ai_tone
from engine.llm_client import LLMError

logger = logging.getLogger(__name__)
router = APIRouter()


class DetectRequest(BaseModel):
    text: str = Field(..., description="待检测正文")
    doc_type: str = Field("summary", description="文书类型: plan | brief | summary")
    use_decision: bool = Field(False, description="可选：开启决策模型二次过滤正则误报")


class RewriteRequest(BaseModel):
    text: str = Field(..., description="待改写正文")
    doc_type: str = Field("summary", description="文书类型: plan | brief | summary")
    findings: list[dict] | None = Field(None, description="可选：指定命中的检测项")


class MaterialDetectRequest(DetectRequest):
    project: str | None = Field(None, description="可选：项目名")
    activity: str | None = Field(None, description="可选：活动目录名")


class MaterialRewriteRequest(RewriteRequest):
    project: str | None = Field(None, description="可选：项目名")
    activity: str | None = Field(None, description="可选：活动目录名")


class MaterialAdoptRequest(BaseModel):
    choice: str = Field(..., description="采纳选择: original | rewritten")
    text: str = Field(..., description="最终采纳的文本")
    doc_type: str = Field("summary", description="文书类型: plan | brief | summary")
    project: str | None = Field(None, description="可选：项目名")
    activity: str | None = Field(None, description="可选：活动目录名")


# --------------------------------------------------------------------------
# 1. 单点 API（给社工服务台管理界面用）
# --------------------------------------------------------------------------

@router.post("/api/ai-tone/detect")
def api_ai_tone_detect(body: DetectRequest, _user=Depends(current_user)):
    try:
        return _ai_tone.detect_ai_tone(body.text, body.doc_type, use_decision=body.use_decision)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.exception("ai-tone detect failed")
        raise HTTPException(status_code=500, detail="去 AI 味检测服务内部异常，请稍后重试") from exc


@router.post("/api/ai-tone/rewrite")
def api_ai_tone_rewrite(body: RewriteRequest, _user=Depends(require_write)):
    try:
        return _ai_tone.rewrite_ai_tone(body.text, body.doc_type, body.findings)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMError as exc:
        logger.warning("ai-tone rewrite upstream LLM error: %s", exc)
        raise HTTPException(status_code=502, detail="上游模型调用失败，请稍后重试") from exc
    except RuntimeError as exc:
        logger.exception("ai-tone rewrite failed")
        raise HTTPException(status_code=500, detail="去 AI 味改写服务内部异常，请稍后重试") from exc


# --------------------------------------------------------------------------
# 2. 工作台封装 API（给社工工作台客户端用）
# --------------------------------------------------------------------------

@router.post("/api/materials/ai-tone/detect")
def api_materials_ai_tone_detect(body: MaterialDetectRequest, _user=Depends(current_user)):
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
    try:
        res = _ai_tone.rewrite_ai_tone(body.text, body.doc_type, body.findings)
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


@router.post("/api/materials/ai-tone/adopt")
def api_materials_ai_tone_adopt(body: MaterialAdoptRequest, _user=Depends(require_write)):
    choice = (body.choice or "").strip().lower()
    if choice not in {"original", "rewritten"}:
        raise HTTPException(status_code=400, detail="choice 必须是 original 或 rewritten")
    try:
        report = _ai_tone.detect_ai_tone(body.text, body.doc_type)
        hit_rules = sorted({f["rule"] for f in (report.get("findings") or []) if f.get("rule")})
        _ai_tone.record_feedback(
            doc_type=report["doc_type"],
            choice=choice,
            rules=hit_rules,
            issue_count=report["issue_count"],
            project=body.project or "",
            activity=body.activity or "",
            excerpt=body.text[:200],
        )
        return {
            "adopted": choice,
            "doc_type": report["doc_type"],
            "project": body.project,
            "activity": body.activity,
            "text": body.text,
            "report": report,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/admin/ai-tone/feedback")
def api_admin_ai_tone_feedback(days: int = 30, _admin=Depends(require_admin)):
    """管理员查看去 AI 味采纳率与高误报候选规则（受控进化审批依据）。"""
    return _ai_tone.summarize_feedback(days=days)
