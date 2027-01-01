"""v7 写端点具名 Pydantic v2 请求契约（extra='forbid'，杜绝静默忽略字段与猜字段）。"""
from __future__ import annotations

from datetime import date as _date
import re as _re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


_ISO_DATE_RE = _re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_MONEY = 9_999_999_999.99  # 精确匹配 PG NUMERIC(12, 2)
MAX_COUNT = 1_000_000


def validate_iso_date_str(v: str | None) -> str | None:
    """校验日期字符串严格符合 YYYY-MM-DD（允许 None 或空串表示未填/不限）。"""
    if v is None:
        return None
    s = str(v).strip()
    if s == "":
        return ""
    if not _ISO_DATE_RE.fullmatch(s):
        raise ValueError(f"日期格式无效：{s!r}，必须为 YYYY-MM-DD")
    try:
        _date.fromisoformat(s)
    except ValueError as exc:
        raise ValueError(f"日期无效：{s!r}，必须为合法的 YYYY-MM-DD") from exc
    return s


def validate_date_range(start: str | None, end: str | None) -> None:
    """当起止日期均非空时，校验开始日期不能晚于结束日期。"""
    s = str(start or "").strip()
    e = str(end or "").strip()
    if s and e and s > e:
        raise ValueError(f"开始日期 {s} 不能晚于结束日期 {e}")


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateProjectBody(_StrictModel):
    name: str = Field(..., min_length=1, description="项目全称")
    slug: str | None = Field(default=None, description="项目唯一标识（缺省同 name）")
    short_name: str = Field(default="", description="侧栏简称")
    suite_id: str = Field(default="", description="模板套系名（留空取默认套系）")
    community: str = Field(default="", description="所在社区")
    funder: str = Field(default="", description="采购方 / 资助方")
    leader_name: str = Field(default="", description="项目负责人")
    worker_names: str = Field(default="", description="执行社工")
    code_prefix: str = Field(default="", description="编号前缀")
    period_start: str = Field(default="", description="合同开始日期 YYYY-MM-DD")
    period_end: str = Field(default="", description="合同结束日期 YYYY-MM-DD")
    total_budget: float = Field(default=0.0, ge=0, le=MAX_MONEY, allow_inf_nan=False, description="总预算（元）")
    extra_meta: dict[str, Any] = Field(default_factory=dict, description="扩展元数据")
    budget_lines: list[dict[str, Any]] = Field(default_factory=list, description="预算科目清单")
    indicators: list[dict[str, Any]] = Field(default_factory=list, description="量化指标清单")

    @field_validator("period_start", "period_end", mode="after")
    @classmethod
    def _val_period_dates(cls, v: str) -> str:
        return validate_iso_date_str(v) or ""

    @model_validator(mode="after")
    def _val_period_range(self) -> "CreateProjectBody":
        validate_date_range(self.period_start, self.period_end)
        return self


class UpdateProjectBody(_StrictModel):
    slug: str | None = None
    name: str | None = None
    short_name: str | None = None
    suite_id: str | None = None
    community: str | None = None
    funder: str | None = None
    leader_name: str | None = None
    worker_names: str | None = None
    code_prefix: str | None = None
    period_start: str | None = None
    period_end: str | None = None
    total_budget: float | None = Field(default=None, ge=0, le=MAX_MONEY, allow_inf_nan=False)
    status: str | None = None
    extra_meta: dict[str, Any] | None = None
    budget_lines: list[dict[str, Any]] | None = None
    indicators: list[dict[str, Any]] | None = None

    @field_validator("period_start", "period_end", mode="after")
    @classmethod
    def _val_period_dates(cls, v: str | None) -> str | None:
        return validate_iso_date_str(v)

    @model_validator(mode="after")
    def _val_period_range(self) -> "UpdateProjectBody":
        validate_date_range(self.period_start, self.period_end)
        return self


class CreateUnitBody(_StrictModel):
    title: str = Field(..., min_length=1, description="服务单元标题")
    unit_kind: Literal["activity", "group", "group_session", "case"] = "activity"
    seq_no: int | None = None
    session_no: int | None = None
    code: str = ""
    indicator_id: str | None = None
    parent_unit_id: str | None = None
    session_count: int = Field(default=5, ge=1, le=50, description="连续小组节数（仅 unit_kind=group 时生效）")
    member_person_ids: list[int] | None = None
    case_person_id: int | None = None
    case_pseudonym: str = ""
    case_stage: Literal["", "intake", "assessment", "plan", "intervention", "evaluation", "closed"] = ""
    case_owner_id: int | None = None
    initial_facts: dict[str, Any] | None = None

    @field_validator("initial_facts", mode="after")
    @classmethod
    def _val_initial_facts_date(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(v, dict):
            return v
        if v.get("occurred_date") not in (None, ""):
            v["occurred_date"] = validate_iso_date_str(v.get("occurred_date"))
        for k in ("expected_count", "actual_count", "volunteer_count", "questionnaire_count"):
            if v.get(k) not in (None, ""):
                val = int(v[k])
                if val < 0 or val > MAX_COUNT:
                    raise ValueError(f"{k} 必须在 0~{MAX_COUNT} 之间")
        if v.get("satisfaction_score") not in (None, ""):
            sc = float(v["satisfaction_score"])
            if sc != sc or sc < 0 or sc > 100:
                raise ValueError("satisfaction_score 必须在 0~100 之间")
        for k in ("planned_budget", "settled_amount"):
            if v.get(k) not in (None, ""):
                amt = float(v[k])
                if amt != amt or amt < 0 or amt > MAX_MONEY:
                    raise ValueError(f"{k} 必须在 0~{MAX_MONEY} 之间")
        return v


class UpdateUnitBody(_StrictModel):
    title: str | None = None
    seq_no: int | None = None
    session_no: int | None = None
    parent_unit_id: str | None = None
    code: str | None = None
    indicator_id: str | None = None
    case_pseudonym: str | None = None
    case_person_id: int | None = None
    case_stage: Literal["", "intake", "assessment", "plan", "intervention", "evaluation", "closed"] | None = None
    case_owner_id: int | None = None
    na_deliverables: list[str] | None = None


class ExpenseItemBody(_StrictModel):
    id: str | None = None
    budget_category: str = "活动物资费"
    item_name: str
    spec: str = ""
    quantity: float = Field(default=1.0, ge=0, le=MAX_COUNT, allow_inf_nan=False)
    unit_price: float = Field(default=0.0, ge=0, le=MAX_MONEY, allow_inf_nan=False)
    amount: float = Field(default=0.0, ge=0, le=MAX_MONEY, allow_inf_nan=False)
    merchant: str = ""
    invoice_no: str = ""
    invoice_date: str = ""
    invoice_asset_id: str | None = None
    is_consumable: bool = False
    sort_order: int = 0

    @field_validator("invoice_date", mode="after")
    @classmethod
    def _val_invoice_date(cls, v: str) -> str:
        return validate_iso_date_str(v) or ""


class PhotoSlotBody(_StrictModel):
    asset_id: str
    slot_seq: int = 1
    doc_key: str = "brief"
    slot_role: str = "activity"
    caption: str = ""
    matched_items: list[str] = Field(default_factory=list)


class UpdateFactsBody(_StrictModel):
    occurred_date: str | None = None
    time_range: str | None = None
    location: str | None = None
    target_audience: str | None = None
    leader_name: str | None = None
    worker_names: str | None = None
    expected_count: int | None = Field(default=None, ge=0, le=MAX_COUNT)
    actual_count: int | None = Field(default=None, ge=0, le=MAX_COUNT)
    volunteer_count: int | None = Field(default=None, ge=0, le=MAX_COUNT)
    questionnaire_count: int | None = Field(default=None, ge=0, le=MAX_COUNT)
    satisfaction_score: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    planned_budget: float | None = Field(default=None, ge=0, le=MAX_MONEY, allow_inf_nan=False)
    settled_amount: float | None = Field(default=None, ge=0, le=MAX_MONEY, allow_inf_nan=False)
    highlights: list[str] | None = None
    plan_payload: dict[str, Any] | None = None
    extra_facts: dict[str, Any] | None = None
    expenses: list[ExpenseItemBody] | None = None
    photo_slots: list[PhotoSlotBody] | None = None

    @field_validator("occurred_date", mode="after")
    @classmethod
    def _val_occurred_date(cls, v: str | None) -> str | None:
        return validate_iso_date_str(v)


class AddNoteBody(_StrictModel):
    content: str = Field(..., min_length=1, description="现场速记内容（自动脱敏高敏信息）")
    source: str = "web"


class ParticipantItemBody(_StrictModel):
    person_id: int = Field(..., description="人员通讯录 ID")
    role: str = "participant"
    attended: bool = True
    note: str = ""


class PutParticipantsBody(_StrictModel):
    items: list[ParticipantItemBody] | None = Field(default=None, description="批量参与者列表")
    person_id: int | None = Field(default=None, description="单条参与者 person_id")
    role: str = "participant"
    attended: bool = True
    note: str = ""

    @model_validator(mode="after")
    def _require_target(self) -> "PutParticipantsBody":
        if self.items is not None:
            if not self.items:
                raise ValueError("items 不能为空数组")
            return self
        if self.person_id is None:
            raise ValueError("需提供非空 items 数组或顶层 person_id")
        return self


class WorkflowBody(_StrictModel):
    action: Literal["submit", "approve", "reject", "reopen"]
    comment: str = ""


class ResolveInboxBody(_StrictModel):
    decision: Literal["apply", "dismiss", "ignore", "cancel"] = "apply"
    override_action: dict[str, Any] | None = None


class RunPackBody(_StrictModel):
    dry_run: bool = Field(default=False, description="为 true 时仅返回预演计划，不写库不调 LLM")
    keys: list[str] | None = Field(default=None, description="仅生成指定交付物 key（如 [\"brief\"]）")
    use_llm: bool = Field(default=True, description="为 false 时走纯模板确定性填充，不调用 LLM")
    de_ai: bool = Field(default=True, description="启用去 AI 味改写（不影响是否调用 LLM，关 LLM 请传 use_llm:false）")
    style: str = Field(default="务实", description="写作风格：务实 / 平实 / 党建 / 轻松活泼")
    force_overwrite_keys: list[str] = Field(default_factory=list, description="允许强制覆盖 WPS 精修锁的 key 列表")


class RollbackBody(_StrictModel):
    force: bool = Field(default=False, description="当前版本为 wps_edited 精修锁时，需显式传 true 才允许回滚")
    reason: str = Field(default="", description="回滚原因（写入审计日志）")


class DismissAuditBody(_StrictModel):
    rule_code: str = Field(..., min_length=1)
    fingerprint: str = ""
    reason: str = "已核实无误"


class UpdateAssetTagsBody(_StrictModel):
    matched_items: list[str] | None = Field(default=None, max_length=100)
    collection_key: str | None = Field(default=None, max_length=64)

    @field_validator("matched_items", mode="after")
    @classmethod
    def _val_matched_items(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        for item in v:
            if len(str(item)) > 100:
                raise ValueError("单个标签长度不能超过 100 个字符")
        return v


class ReviewCommentBody(_StrictModel):
    content: str = Field(..., min_length=1, max_length=2000)
    deliverable_key: str = ""


class DeliverableStatusBody(_StrictModel):
    status: Literal["active", "na"] = "active"


class BatchResolveInboxBody(_StrictModel):
    decision: Literal["apply", "dismiss", "ignore", "cancel"] = "apply"
    inbox_ids: list[str] | None = None

    @field_validator("inbox_ids", mode="after")
    @classmethod
    def _val_inbox_ids(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        if not v:
            raise ValueError("inbox_ids 不能为空列表；如需全量处理请省略 inbox_ids 字段")
        cleaned = [str(x).strip() for x in v if str(x).strip()]
        if not cleaned:
            raise ValueError("inbox_ids 不能仅包含空白 ID；如需全量处理请省略 inbox_ids 字段")
        return cleaned


class BatchWorkflowBody(_StrictModel):
    unit_ids: list[str] = Field(..., min_length=1)
    action: Literal["submit", "approve", "reject", "reopen"]
    comment: str = ""


class ExportPackJobBody(_StrictModel):
    date_start: str | None = None
    date_end: str | None = None
    unit_ids: list[str] | None = None

    @field_validator("date_start", "date_end", mode="after")
    @classmethod
    def _val_export_dates(cls, v: str | None) -> str | None:
        return validate_iso_date_str(v)

    @field_validator("unit_ids", mode="after")
    @classmethod
    def _val_unit_ids(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        cleaned = [str(x).strip() for x in v if str(x).strip()]
        if not cleaned:
            raise ValueError("unit_ids 不能为空列表；如需导出全部单元请省略 unit_ids 字段")
        return cleaned

    @model_validator(mode="after")
    def _val_export_range(self) -> "ExportPackJobBody":
        validate_date_range(self.date_start, self.date_end)
        return self


class CreateProjectExpenseBody(_StrictModel):
    item_name: str = Field(..., min_length=1)
    budget_category: str = "管理费"
    amount: float = Field(default=0.0, ge=0, le=MAX_MONEY, allow_inf_nan=False)
    incurred_date: str = ""
    reimbursement_status: Literal["unclaimed", "submitted", "paid"] = "unclaimed"
    note: str = ""
    invoice_asset_id: str | None = None

    @field_validator("incurred_date", mode="after")
    @classmethod
    def _val_incurred_date(cls, v: str) -> str:
        return validate_iso_date_str(v) or ""


class UpdateProjectExpenseBody(_StrictModel):
    item_name: str | None = None
    budget_category: str | None = None
    amount: float | None = Field(default=None, ge=0, le=MAX_MONEY, allow_inf_nan=False)
    incurred_date: str | None = None
    reimbursement_status: Literal["unclaimed", "submitted", "paid"] | None = None
    note: str | None = None
    invoice_asset_id: str | None = None

    @field_validator("incurred_date", mode="after")
    @classmethod
    def _val_incurred_date(cls, v: str | None) -> str | None:
        return validate_iso_date_str(v)


class StageReportBody(_StrictModel):
    report_kind: Literal["quarterly", "midterm", "final", "progress_table", "media_list"] = "quarterly"
    date_start: str | None = None
    date_end: str | None = None
    title: str = ""
    save_as_deliverable: bool = True

    @field_validator("date_start", "date_end", mode="after")
    @classmethod
    def _val_report_dates(cls, v: str | None) -> str | None:
        return validate_iso_date_str(v)

    @model_validator(mode="after")
    def _val_report_range(self) -> "StageReportBody":
        validate_date_range(self.date_start, self.date_end)
        return self


class AddGroupSessionBody(_StrictModel):
    title: str = ""
    occurred_date: str = ""

    @field_validator("occurred_date", mode="after")
    @classmethod
    def _val_session_date(cls, v: str) -> str:
        return validate_iso_date_str(v) or ""


class GenerateUnitImageBody(_StrictModel):
    scene: Literal["poster", "cover", "illustration"] = "poster"
    style: Literal["warm_community", "modern_poster", "paper_cut", "watercolor"] = "warm_community"
    size: Literal["1024x1024", "1024x1536", "1536x1024"] = "1024x1024"
    prompt: str = Field(default="", max_length=1500)
    model: str = Field(default="", max_length=120)


class GenerateCatalogBody(_StrictModel):
    title: str | None = Field(default=None, max_length=200, description="可选覆盖单元标题")
    project_code: str | None = Field(default=None, max_length=100, description="可选覆盖项目/活动编号")
    worker_names: str | None = Field(default=None, max_length=200, description="可选覆盖项目社工/执行社工")
    leader_name: str | None = Field(default=None, max_length=200, description="可选覆盖项目负责人")
    archiver: str | None = Field(default=None, max_length=200, description="可选覆盖归档人")
    archive_date: str | None = Field(default=None, max_length=40, description="可选覆盖归档日期（YYYY-MM-DD 或中文日期）")
    force: bool = Field(default=False, description="为 true 时允许覆盖 WPS 精修锁")
    save_as_deliverable: bool = Field(default=True, description="是否保存为单元 catalog 交付物")


class SatisfactionEntryBody(_StrictModel):
    file: str = Field(..., min_length=1, max_length=200)
    page: int | None = None
    score: float | None = Field(default=None, ge=0, le=100)
    satisfied: bool | None = None
    dims: list[float] | None = None
    gains: list[str] | None = None
    opinion: str = ""
    blank: bool = False
    method: str = "manual"

    @model_validator(mode="after")
    def _val_blank_mutex(self) -> "SatisfactionEntryBody":
        if self.blank and (self.score is not None or self.satisfied is not None or bool(self.dims)):
            raise ValueError("空白问卷（blank=true）不能同时填写 score / satisfied / dims")
        return self


class PutSatisfactionBody(_StrictModel):
    entries: list[SatisfactionEntryBody]
    auto_fill: bool = False
    force_fill: bool = False
    allow_clear: bool = Field(default=False, description="显式传 true 才允许用空数组清空已录明细")


class ScanSatisfactionBody(_StrictModel):
    asset_id: str | None = None
    use_vlm: bool = True
    overwrite_manual: bool = False
    auto_fill: bool = True
    force_fill: bool = False


class FillSatisfactionBody(_StrictModel):
    force: bool = False


class ScanSigninBody(_StrictModel):
    asset_id: str | None = None
    apply_to_facts: bool = True


INBOX_OPENAPI_EXTRA: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "required": ["raw_text"],
                    "additionalProperties": False,
                    "properties": {
                        "raw_text": {"type": "string", "description": "速记文本"},
                        "auto_apply": {"type": "boolean", "default": False, "description": "是否自动采纳入账"},
                    },
                }
            },
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "properties": {
                        "files": {"type": "array", "items": {"type": "string", "format": "binary"}},
                        "raw_text": {"type": "string"},
                        "auto_apply": {"type": "boolean", "default": False},
                    },
                }
            },
        },
    }
}
