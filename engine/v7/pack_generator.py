"""v7 三脉冲同源生成引擎（Pre / Post / Finance Pack）与 WPS 精修保护锁。

核心准则：
1. 唯一数据源：只从 PG（v7_projects + v7_service_units + v7_unit_facts + notes + expenses + participants）
   组装填充数据，绝不再扫磁盘正则抠旧 Word；
2. 时序红线：`post_pack`（活动刚结束赶简报）默认 `include_plan_materials=False`，
   严禁将计划书里未核实的预算拟购物资硬塞进简报正文；
3. WPS 精修锁：`source == 'wps_edited'` 的交付物除非显式列入 `force_overwrite_keys`，
   否则一律跳过保护，绝不静默覆盖人工修改版；
4. 历史回滚：每次覆盖生成保留最近 5 份 `history_asset_ids`，支持 `rollback_deliverable` 秒级恢复。
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable

from engine import ai_tone as _ai_tone
from engine import calc as _calc
from engine import fill as _fill
from engine import invoice_report as _inv_report
from engine import llm as _llm
from engine import suites
from . import blob_store as _blobs
from . import catalog as _catalog
from . import db as _db
from . import repo as _repo
from . import satisfaction as _satisfaction
from . import series_and_case as _series

log = logging.getLogger("socialwork.v7.packs")

_BANNER_KEYWORDS = ("横幅", "全景", "合影", "开场", "签到")


def _snapshot_of(facts: dict[str, Any]) -> dict[str, Any]:
    return {
        "occurred_date": str(facts.get("occurred_date") or ""),
        "location": str(facts.get("location") or ""),
        "actual_count": facts.get("actual_count"),
        "expected_count": facts.get("expected_count"),
        "questionnaire_count": facts.get("questionnaire_count"),
        "settled_amount": facts.get("settled_amount"),
    }


def _expand_plan_rows(data: dict[str, Any], plan: dict[str, Any]) -> None:
    """将 plan 的 环节/预计困难/物资 展开成带序号占位符（内联自 engine/activity.py）。"""
    specs = {
        "环节": ({"阶段": "环节阶段", "时间": "环节时间", "内容": "环节内容", "物资": "环节物资", "人员": "环节人员", "备注": "环节备注"}, 5, False),
        "预计困难": ({"困难": "预计困难", "方案": "解决方案"}, 2, False),
        "物资": ({"类别": "物资类别", "名称": "物资名称", "规格": "物资规格", "单价": "物资单价"}, 5, True),
    }
    stage_alias = {"阶段": "安排阶段", "时间": "安排时间", "内容": "安排内容", "物资": "安排物资", "人员": "安排人员", "备注": "安排备注"}
    qty_re = re.compile(r"^\s*(\d+(?:\.\d+)?)")

    def _num(v: Any) -> float | None:
        m = qty_re.match(str(v or ""))
        return float(m.group(1)) if m else None

    def _fmt(val: float) -> str:
        return f"{val:.2f}".rstrip("0").rstrip(".") if val != int(val) else str(int(val))

    for key, (cols, limit, is_mat) in specs.items():
        rows = plan.get(key)
        if not isinstance(rows, (list, tuple)):
            continue
        total = 0.0
        got_total = False
        for seq in range(1, limit + 1):
            item = rows[seq - 1] if seq <= len(rows) and isinstance(rows[seq - 1], dict) else {}
            for src, prefix in cols.items():
                val = str(item.get(src) or "").strip()
                data[f"{prefix}_{seq}"] = val
                if key == "环节" and src in stage_alias:
                    data.setdefault(f"{stage_alias[src]}_{seq}", val)
            if is_mat:
                price, qty = _num(item.get("单价")), _num(item.get("规格"))
                if price is not None and qty is not None:
                    sub = price * qty
                    data[f"物资小计_{seq}"] = _fmt(sub)
                    total += sub
                    got_total = True
                else:
                    data[f"物资小计_{seq}"] = ""
        if is_mat:
            data["合计金额"] = _fmt(total) if got_total else ""


def _resolve_template(
    suite_name: str,
    tpl_filename: str,
    template_resolver: Callable[[str, str], Path] | None,
) -> Path | None:
    if not tpl_filename:
        return None
    if template_resolver is not None:
        p = template_resolver(suite_name, tpl_filename)
        return Path(p) if p and Path(p).is_file() else None
    try:
        return suites.find_template(Path(tpl_filename).stem, suite=suite_name)
    except Exception:
        return None


def _is_wps_protected(
    conn: Any,
    project_id: str,
    unit_id: str,
    deliverable_key: str,
    force_overwrite_keys: set[str],
) -> bool:
    if deliverable_key in force_overwrite_keys:
        return False
    existing = _repo.get_deliverable(conn, project_id, deliverable_key, unit_id=unit_id)
    return bool(existing and existing.get("source") == "wps_edited")


def _rmb_upper_safe(amount: float) -> str:
    try:
        return _calc.rmb_upper(round(float(amount or 0.0), 2))
    except Exception:
        return ""


def _cn_date_text(iso_date: str) -> str:
    raw = str(iso_date or "").strip()
    parts = raw.split("-")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return f"{int(parts[0])}年{int(parts[1])}月{int(parts[2])}日"
    return raw


def build_fill_data_from_facts(
    conn: Any,
    unit_id: str,
    *,
    include_plan_materials: bool = False,
) -> dict[str, Any]:
    """从 PG 唯一真相源构造模板填充 dict 与 LLM facts dict。

    `include_plan_materials=False`（`post_pack` 默认）：严格禁止把计划书里未核实的
    预算拟购物资塞进简报数据，仅引用真实已录入的 `v7_unit_expenses`。
    """
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    proj = _repo.get_project(conn, unit["project_id"]) or {}
    facts = _repo.ensure_unit_facts(conn, unit_id)
    notes = _repo.list_unit_notes(conn, unit_id)
    expenses = _repo.list_unit_expenses(conn, unit_id)
    participants = _repo.list_participants(conn, unit_id)

    plan_payload = facts.get("plan_payload") if isinstance(facts.get("plan_payload"), dict) else {}
    highlights = [str(x).strip() for x in (facts.get("highlights") or []) if str(x).strip()]
    note_texts = [str(n.get("content") or "").strip() for n in notes if str(n.get("content") or "").strip()]

    date_cn = _cn_date_text(str(facts.get("occurred_date") or ""))
    time_range = str(facts.get("time_range") or "").strip()
    act_time = f"{date_cn} {time_range}".strip() if time_range else date_cn

    actual_count = facts.get("actual_count")
    if actual_count is None and participants:
        att_cnt = sum(1 for p in participants if p.get("attended"))
        if att_cnt > 0:
            actual_count = att_cnt

    expense_total = round(sum(float(e.get("amount") or 0.0) for e in expenses), 2) if expenses else None
    settled_val = facts.get("settled_amount") if facts.get("settled_amount") is not None else expense_total

    data: dict[str, Any] = {
        "项目名称": str(proj.get("name") or ""),
        "社区名称": str(proj.get("community") or ""),
        "联系电话": str((proj.get("extra_meta") or {}).get("contact_phone") or ""),
        "项目编号": str(unit.get("code") or ""),
        "活动编号": str(unit.get("code") or ""),
        "活动名称": str(unit.get("title") or ""),
        "活动时间": act_time,
        "活动时间_cn": date_cn,
        "年月日": date_cn,
        "填表日期": date_cn,
        "活动地点": str(facts.get("location") or ""),
        "服务对象": str(facts.get("target_audience") or ""),
        "项目负责人": str(facts.get("leader_name") or proj.get("leader_name") or ""),
        "执行社工": str(facts.get("worker_names") or proj.get("worker_names") or ""),
        "项目社工": str(facts.get("worker_names") or proj.get("worker_names") or ""),
        "归档人": str(facts.get("worker_names") or proj.get("worker_names") or facts.get("leader_name") or proj.get("leader_name") or ""),
        "预计人数": str(facts["expected_count"]) if facts.get("expected_count") is not None else "",
        "实际人数": str(actual_count) if actual_count is not None else "",
        "志愿者人数": str(facts["volunteer_count"]) if facts.get("volunteer_count") is not None else "",
        "测评人数": str(facts["questionnaire_count"]) if facts.get("questionnaire_count") is not None else "",
        "平均分": str(facts["satisfaction_score"]) if facts.get("satisfaction_score") is not None else "",
        "预算金额": f"{float(facts['planned_budget']):.2f}" if facts.get("planned_budget") is not None else "",
        "决算金额": f"{float(settled_val):.2f}" if settled_val is not None else "",
        "合计金额": f"{float(settled_val):.2f}" if settled_val is not None else "",
        "人民币大写": _rmb_upper_safe(settled_val) if settled_val is not None else "",
    }

    if note_texts:
        data["现场速记"] = "\n".join(note_texts)
    if highlights:
        data["现场亮点"] = "；".join(highlights)

    # 展开计划书结构化行（仅当 pre_pack 或显式允许时才把预算拟购物资放入 fill_data）
    if isinstance(plan_payload.get("环节"), list):
        for idx, step in enumerate(plan_payload["环节"], start=1):
            if not isinstance(step, dict):
                continue
            for src_k, dst_p in (
                ("阶段", "环节阶段"),
                ("时间", "环节时间"),
                ("内容", "环节内容"),
                ("物资", "环节物资"),
                ("人员", "环节人员"),
                ("备注", "环节备注"),
            ):
                data[f"{dst_p}_{idx}"] = str(step.get(src_k) or "")

    if isinstance(plan_payload.get("预计困难"), list):
        for idx, d in enumerate(plan_payload["预计困难"], start=1):
            if not isinstance(d, dict):
                continue
            data[f"预计困难_{idx}"] = str(d.get("困难") or "")
            data[f"解决方案_{idx}"] = str(d.get("方案") or "")

    if include_plan_materials:
        for src_keys, dst_key in (
            (("背景", "活动背景内容"), "活动背景内容"),
            (("目的", "活动目的内容"), "活动目的内容"),
            (("目标", "活动目标内容"), "活动目标内容"),
            (("目标人群",), "目标人群"),
            (("宣传方式",), "宣传方式"),
            (("筛选方式",), "筛选方式"),
            (("项目社工人数",), "项目社工人数"),
        ):
            for sk in src_keys:
                val = str(plan_payload.get(sk) or "").strip()
                if val:
                    data[dst_key] = val
                    break
        if not data.get("目标人群") and data.get("服务对象"):
            data["目标人群"] = data["服务对象"]

    if include_plan_materials and isinstance(plan_payload.get("物资"), list):
        total = 0.0
        for idx, m in enumerate(plan_payload["物资"], start=1):
            if not isinstance(m, dict):
                continue
            data[f"物资类别_{idx}"] = str(m.get("类别") or "")
            data[f"物资名称_{idx}"] = str(m.get("名称") or "")
            spec_text = str(m.get("规格") or "").strip()
            data[f"物资规格_{idx}"] = spec_text
            try:
                price = float(str(m.get("单价") or "0").replace("元", "").strip() or 0.0)
            except (TypeError, ValueError):
                price = 0.0
            raw_qty = m.get("数量")
            if raw_qty not in (None, ""):
                try:
                    qty = float(str(raw_qty).replace("份", "").replace("个", "").strip() or 1.0)
                except (TypeError, ValueError):
                    qty = 1.0
            else:
                m_qty = re.match(r"^\s*(\d+(?:\.\d+)?)", spec_text)
                qty = float(m_qty.group(1)) if m_qty else 1.0
            raw_sub = m.get("小计")
            sub = 0.0
            if raw_sub not in (None, ""):
                try:
                    sub = float(str(raw_sub).replace("元", "").strip() or 0.0)
                except (TypeError, ValueError):
                    sub = 0.0
            if sub <= 0 and price > 0:
                sub = round(price * qty, 2)
            total += sub
            data[f"物资单价_{idx}"] = f"{price:.2f}" if price else ""
            data[f"物资小计_{idx}"] = f"{sub:.2f}" if sub else ""
        if total > 0:
            data["合计金额"] = f"{total:.2f}"
            data["人民币大写"] = _rmb_upper_safe(total)
        elif facts.get("planned_budget") is not None:
            pb = round(float(facts["planned_budget"]), 2)
            data["合计金额"] = f"{pb:.2f}"
            data["人民币大写"] = _rmb_upper_safe(pb)

    # 已确认的实际报销明细行（用于 finance_pack 决算表与简报已确认事实引用）
    if expenses:
        confirmed_items = [str(e.get("item_name") or "").strip() for e in expenses if str(e.get("item_name") or "").strip()]
        if confirmed_items:
            data["已确认物资"] = "、".join(confirmed_items)
        for idx, e in enumerate(expenses, start=1):
            item_name = str(e.get("item_name") or "")
            spec_str = str(e.get("spec") or (f"{e.get('quantity') or 1}" if e.get("quantity") else ""))
            uprice_str = f"{float(e.get('unit_price') or 0.0):.2f}"
            amt_str = f"{float(e.get('amount') or 0.0):.2f}"
            note_str = str(e.get("merchant") or e.get("invoice_no") or "")
            data[f"支出类别_{idx}"] = str(e.get("budget_category") or "")
            data[f"支出名称_{idx}"] = item_name
            data[f"支出规格_{idx}"] = spec_str
            data[f"支出数量_{idx}"] = str(e.get("quantity") or 1)
            data[f"支出单价_{idx}"] = uprice_str
            data[f"支出金额_{idx}"] = amt_str
            data[f"商户_{idx}"] = str(e.get("merchant") or "")
            # 兼容益嘉仁等模板套 08-决算表.docx 占位符命名
            data[f"物品名称_{idx}"] = item_name
            data[f"规格_{idx}"] = spec_str
            data[f"单价_{idx}"] = uprice_str
            data[f"金额_{idx}"] = amt_str
            data[f"备注_{idx}"] = note_str
    return data


def select_unit_photos_for_doc(
    conn: Any,
    unit_id: str,
    *,
    doc_key: str = "brief",
    max_activity: int = 6,
    max_material: int = 3,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """报销优先配图选择：显式槽位 > 横幅全景 > 命中非耗材报销品名的照片 > 其他活动照。"""
    slots = _repo.list_photo_slots(conn, unit_id, doc_key=doc_key)
    act_picks: list[dict[str, Any]] = []
    mat_picks: list[dict[str, Any]] = []
    used_aids: set[str] = set()

    for slt in slots:
        asset = _blobs.get_asset(conn, slt["asset_id"])
        if not asset:
            continue
        item = {
            "asset_id": asset["id"],
            "blob_rel_path": asset["blob_rel_path"],
            "orig_filename": asset["orig_filename"],
            "caption": str(slt.get("caption") or "").strip(),
            "matched_items": list(slt.get("matched_items") or []),
            "slot_role": slt.get("slot_role") or "activity",
        }
        if item["slot_role"] == "material":
            mat_picks.append(item)
        else:
            act_picks.append(item)
        used_aids.add(asset["id"])

    # 自动补足未显式绑定的槽位
    non_consumable = {
        str(e.get("item_name") or "").strip()
        for e in _repo.list_unit_expenses(conn, unit_id)
        if not e.get("is_consumable") and str(e.get("item_name") or "").strip()
    }
    rows = _db.fetchall_dict(
        conn,
        "SELECT * FROM v7_assets WHERE unit_id = %s AND media_kind = 'photo' ORDER BY created_at, id",
        (unit_id,),
    )
    candidates: list[tuple[int, dict[str, Any]]] = []
    for r in rows:
        if r["id"] in used_aids:
            continue
        meta = _db.json_loads(r.get("extracted_meta"), {})
        if meta.get("signed_for") or meta.get("collection_key") == "invoices":
            continue
        fname = str(r.get("orig_filename") or "")
        ocr = str(r.get("ocr_text") or "")
        matched = [str(x) for x in (meta.get("matched_items") or []) if str(x).strip()]
        hit_expense = [m for m in matched if m in non_consumable]
        is_banner = any(kw in fname or kw in ocr for kw in _BANNER_KEYWORDS)
        # 优先级：0=横幅全景 1=命中非耗材报销物 2=物资照 3=普通活动照
        if is_banner:
            rank = 0
            cap = "活动横幅与现场全景"
        elif hit_expense:
            rank = 1
            cap = f"发放/使用{'、'.join(hit_expense[:2])}"
        elif meta.get("collection_key") == "photos_material":
            rank = 2
            cap = f"物资实物（{'、'.join(matched[:2])}）" if matched else "活动物资展示"
        else:
            rank = 3
            cap = "活动现场"
        candidates.append(
            (
                rank,
                {
                    "asset_id": r["id"],
                    "blob_rel_path": r["blob_rel_path"],
                    "orig_filename": fname,
                    "caption": cap,
                    "matched_items": matched,
                    "collection_key": meta.get("collection_key") or "photos_activity",
                },
            )
        )
    candidates.sort(key=lambda t: (t[0], t[1]["orig_filename"]))

    for _rank, cand in candidates:
        if cand["collection_key"] == "photos_material" and len(mat_picks) < max_material:
            mat_picks.append(cand)
        elif len(act_picks) < max_activity:
            act_picks.append(cand)
        elif cand["matched_items"] and len(mat_picks) < max_material:
            mat_picks.append(cand)

    return act_picks[:max_activity], mat_picks[:max_material]


class WpsLockRollbackError(ValueError):
    """尝试回滚处于 wps_edited 人工精修锁状态的交付物但未显式传 force=True。"""

    def __init__(self, message: str, *, current_asset_id: str | None, current_sha256: str) -> None:
        super().__init__(message)
        self.current_asset_id = current_asset_id
        self.current_sha256 = current_sha256


def rollback_deliverable(
    conn: Any,
    project_id: str,
    deliverable_key: str,
    *,
    unit_id: str | None = None,
    force: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """从 `history_asset_ids` 恢复交付物的上一版本；`wps_edited` 锁需显式 `force=True`。

    返回 `(updated_deliverable, rollback_meta)`。
    """
    existing = _repo.get_deliverable(conn, project_id, deliverable_key, unit_id=unit_id)
    if not existing:
        raise FileNotFoundError(f"交付物不存在：{deliverable_key}")
    history = list(existing.get("history_asset_ids") or [])
    if not history:
        raise ValueError("没有可回滚的历史版本")

    cur_aid = existing.get("current_asset_id")
    cur_asset = _blobs.get_asset(conn, cur_aid) if cur_aid else None
    cur_sha = str((cur_asset or {}).get("sha256") or "")
    from_source = str(existing.get("source") or "")

    if from_source == "wps_edited" and not force:
        raise WpsLockRollbackError(
            "当前版本为 WPS 人工精修稿，为防误回滚请显式传 force: true",
            current_asset_id=cur_aid,
            current_sha256=cur_sha,
        )

    prev_aid = history.pop(0)
    prev_asset = _blobs.get_asset(conn, prev_aid) if prev_aid else None
    prev_sha = str((prev_asset or {}).get("sha256") or "")
    if cur_aid and cur_aid != prev_aid:
        history.append(cur_aid)
    _db.execute_write(
        conn,
        """
        UPDATE v7_deliverables
        SET current_asset_id = %s,
            history_asset_ids = %s,
            source = 'generated'
        WHERE id = %s
        """,
        (prev_aid, _db.json_dumps(history[: _repo.HISTORY_LIMIT]), existing["id"]),
    )
    conn.commit()
    updated = _repo.get_deliverable(conn, project_id, deliverable_key, unit_id=unit_id) or existing
    meta = {
        "deliverable_key": deliverable_key,
        "from_asset_id": cur_aid,
        "from_sha256": cur_sha,
        "from_source": from_source,
        "to_asset_id": prev_aid,
        "to_sha256": prev_sha,
        "forced": bool(force),
    }
    return updated, meta


def _render_and_store(
    conn: Any,
    *,
    project_id: str,
    unit_id: str,
    deliverable_key: str,
    tpl_path: Path,
    export_name: str,
    fill_data: dict[str, Any],
    facts: dict[str, Any],
    images: dict[str, Path] | None = None,
    blobs_root: Path | str | None = None,
    uploaded_by: str = "",
) -> dict[str, Any]:
    suffix = tpl_path.suffix.lower() or ".docx"
    fd, tmp_name = tempfile.mkstemp(prefix=f"sw-v7-{deliverable_key}-", suffix=suffix)
    os.close(fd)
    out_path = Path(tmp_name)
    try:
        render_res = _fill.render(tpl_path, out_path, fill_data, images=images)
        asset, dlv = _blobs.store_generated_deliverable(
            conn,
            out_path.read_bytes(),
            project_id=project_id,
            unit_id=unit_id,
            deliverable_key=deliverable_key,
            filename=export_name,
            media_kind="xlsx" if suffix == ".xlsx" else "docx",
            uploaded_by=uploaded_by,
            extracted_meta={"deliverable_key": deliverable_key, "render_stats": render_res},
            based_on_facts_rev=int(facts.get("facts_rev") or 1),
            facts_snapshot=_snapshot_of(facts),
            blobs_root=blobs_root,
        )
        return {"deliverable_key": deliverable_key, "asset_id": asset["id"], "filename": export_name, "deliverable": dlv}
    finally:
        out_path.unlink(missing_ok=True)


def default_llm_writer(
    task: str,
    facts: dict[str, Any],
    *,
    context_block: str = "",
    style: str = "务实",
) -> dict[str, Any]:
    """生产默认 LLM 写作适配器；未配置 API Key 时安全降级为空字典，绝不中断出稿。"""
    try:
        data = dict(facts or {})
        if context_block:
            data["__context_block"] = context_block
        res = _llm.write(task, data, style=(style or "务实"))
        return res if isinstance(res, dict) else {}
    except Exception as exc:
        log.warning("v7 LLM 写作跳过 (%s): %s", task, exc)
        return {}


def _call_llm_if_provided(
    llm_fn: Callable[..., dict[str, Any]] | None,
    task: str,
    facts: dict[str, Any],
    *,
    context_block: str = "",
    de_ai: bool = True,
) -> dict[str, Any]:
    if llm_fn is None:
        return {}
    generated = llm_fn(task, facts, context_block=context_block) or {}
    if not isinstance(generated, dict):
        return {}
    clean = {k: v for k, v in generated.items() if not str(k).startswith("_")}
    if de_ai and clean:
        try:
            clean, _stats = _ai_tone.polish_generated_fields(clean, task)
        except Exception as exc:
            log.debug("去 AI 味后处理跳过 (%s): %s", task, exc)
    return clean


_PRE_TARGETS = [
    ("plan", "template", "plan"),
    ("notice", "template", "notice"),
    ("signin", "blank_template", None),
    ("satisfaction_raw", "blank_template", None),
]
_POST_TARGETS = [
    ("brief", "template", "brief", True),
    ("supervision", "draft_template", "supervision", True),
    ("summary", "template", "summary", True),
]


def _validate_pack_keys(pack_kind: str, wanted: set[str] | None, allowed: set[str]) -> None:
    if not wanted:
        return
    unknown = wanted - allowed
    if unknown:
        raise ValueError(
            f"打包类型 {pack_kind} 不支持以下交付物键：{', '.join(sorted(unknown))}"
            f"（支持：{', '.join(sorted(allowed))}）"
        )


def _expand_settlement_docx_rows(tpl_path: Path, out_tpl_path: Path, expense_count: int) -> Path:
    """若费用明细行数超过决算表模板占位行数，动态深拷贝最后一条明细行并重编号插入合计行之前。"""
    if expense_count <= 6:
        return tpl_path
    import copy
    from docx import Document

    doc = Document(str(tpl_path))
    item_re = re.compile(r"\{\{物品名称_(\d+)\}\}")
    matched_tbl = None
    max_idx = 0
    base_row_idx = -1
    for tbl in doc.tables:
        for ri, row in enumerate(tbl.rows):
            row_text = " ".join(c.text for c in row.cells)
            m = item_re.search(row_text)
            if m:
                n = int(m.group(1))
                if n > max_idx:
                    max_idx = n
                    matched_tbl = tbl
                    base_row_idx = ri
    if matched_tbl is None or max_idx <= 0 or expense_count <= max_idx:
        return tpl_path

    base_tr = matched_tbl.rows[base_row_idx]._tr
    anchor_tr = base_tr
    suffix_re = re.compile(rf"_{max_idx}(?=\}}\}})")
    for new_idx in range(max_idx + 1, expense_count + 1):
        new_tr = copy.deepcopy(base_tr)
        tc_list = new_tr.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tc")
        for ci, tc in enumerate(tc_list):
            t_nodes = tc.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")
            full = "".join(n.text or "" for n in t_nodes)
            if ci == 0 and full.strip() == str(max_idx):
                if t_nodes:
                    t_nodes[0].text = str(new_idx)
                    for extra in t_nodes[1:]:
                        extra.text = ""
                continue
            replaced = suffix_re.sub(f"_{new_idx}", full)
            if replaced != full and t_nodes:
                t_nodes[0].text = replaced
                for extra in t_nodes[1:]:
                    extra.text = ""
        anchor_tr.addnext(new_tr)
        anchor_tr = new_tr

    doc.save(str(out_tpl_path))
    return out_tpl_path


def plan_pack(
    conn: Any,
    unit_id: str,
    pack_kind: str,
    *,
    keys: list[str] | set[str] | None = None,
    force_overwrite_keys: set[str] | None = None,
    use_llm: bool = True,
    de_ai: bool = True,
    template_resolver: Callable[[str, str], Path] | None = None,
    invoice_detail_template: Path | None = None,
) -> dict[str, Any]:
    """纯只读预演：返回将会生成的 key、匹配模板、精修锁冲突与预期 LLM 调用（0 写库、0 调 LLM）。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    pid = unit["project_id"]
    proj = _repo.get_project(conn, pid) or {}
    suite_name = str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME)
    profile = suites.suite_unit_profile(suite_name, unit_kind=str(unit.get("unit_kind") or "activity"))
    spec_map = {str(s["key"]): s for s in profile.get("deliverables") or [] if s.get("key")}
    forced = set(force_overwrite_keys or ())
    wanted = {str(k).strip() for k in keys if str(k).strip()} if keys else None
    pk = str(pack_kind or "").strip().lower()

    planned_keys: list[str] = []
    templates: dict[str, str] = {}
    missing_templates: list[str] = []
    lock_conflicts: list[str] = []
    llm_calls: list[str] = []

    if pk in ("pre_pack", "post_pack"):
        items = _PRE_TARGETS if pk == "pre_pack" else [(k, f, t) for k, f, t, _ in _POST_TARGETS]
        allowed_pk = {k for k, _, _ in items}
        if pk == "post_pack":
            allowed_pk.add("satisfaction_summary")
        _validate_pack_keys(pk, wanted, allowed_pk)
        for dkey, tpl_field, llm_task in items:
            if wanted is not None and dkey not in wanted:
                continue
            spec = spec_map.get(dkey)
            if not spec:
                continue
            planned_keys.append(dkey)
            if _is_wps_protected(conn, pid, unit_id, dkey, forced):
                lock_conflicts.append(dkey)
            tpl_name = str(spec.get(tpl_field) or spec.get("template") or "")
            tpl_path = _resolve_template(suite_name, tpl_name, template_resolver)
            if tpl_path is None:
                missing_templates.append(dkey)
            else:
                templates[dkey] = tpl_path.name
            if use_llm and llm_task and dkey not in lock_conflicts and dkey not in missing_templates:
                llm_calls.append(dkey)
        if pk == "post_pack" and (wanted is None or "satisfaction_summary" in wanted):
            sat_spec = spec_map.get("satisfaction_summary")
            if sat_spec:
                planned_keys.append("satisfaction_summary")
                if _is_wps_protected(conn, pid, unit_id, "satisfaction_summary", forced):
                    lock_conflicts.append("satisfaction_summary")
                sat_tpl = _resolve_template(suite_name, str(sat_spec.get("template") or "满意度测评汇总表.docx"), template_resolver)
                templates["satisfaction_summary"] = sat_tpl.name if sat_tpl is not None else "builtin:满意度测评汇总表.docx"
    elif pk == "finance_pack":
        _validate_pack_keys(pk, wanted, {"settlement", "invoice_detail", "reimbursement", "catalog"})
        if wanted is None or "settlement" in wanted:
            s_spec = spec_map.get("settlement")
            if s_spec:
                planned_keys.append("settlement")
                if _is_wps_protected(conn, pid, unit_id, "settlement", forced):
                    lock_conflicts.append("settlement")
                tp = _resolve_template(suite_name, str(s_spec.get("template") or "决算表.docx"), template_resolver)
                if tp is None:
                    missing_templates.append("settlement")
                else:
                    templates["settlement"] = tp.name
        if wanted is None or "invoice_detail" in wanted:
            planned_keys.append("invoice_detail")
            det_tpl = Path(invoice_detail_template) if invoice_detail_template else _inv_report.default_template()
            if _is_wps_protected(conn, pid, unit_id, "invoice_detail", forced):
                lock_conflicts.append("invoice_detail")
            if det_tpl.is_file():
                templates["invoice_detail"] = det_tpl.name
            else:
                missing_templates.append("invoice_detail")
        if wanted is None or "reimbursement" in wanted:
            r_spec = spec_map.get("reimbursement")
            if r_spec:
                planned_keys.append("reimbursement")
                if _is_wps_protected(conn, pid, unit_id, "reimbursement", forced):
                    lock_conflicts.append("reimbursement")
                r_tp = _resolve_template(suite_name, str(r_spec.get("template") or "报销单.xlsx"), template_resolver)
                if r_tp is None:
                    missing_templates.append("reimbursement")
                else:
                    templates["reimbursement"] = r_tp.name
        if wanted is not None and "catalog" in wanted:
            planned_keys.append("catalog")
            if _is_wps_protected(conn, pid, unit_id, "catalog", forced):
                lock_conflicts.append("catalog")
            cat_tpl = _catalog._resolve_catalog_template(suite_name, template_resolver=template_resolver)
            templates["catalog"] = cat_tpl.name if cat_tpl is not None else "builtin:活动目录.docx"
    elif pk == "case_pack":
        for sp in profile.get("deliverables") or []:
            dkey = str(sp.get("key") or "")
            if not dkey or sp.get("kind") == "asset_collection":
                continue
            if wanted is not None and dkey not in wanted:
                continue
            planned_keys.append(dkey)
            if _is_wps_protected(conn, pid, unit_id, dkey, forced):
                lock_conflicts.append(dkey)
            tp = _resolve_template(suite_name, str(sp.get("template") or ""), template_resolver)
            if tp is None:
                missing_templates.append(dkey)
            else:
                templates[dkey] = tp.name
    else:
        raise ValueError(f"不支持的打包类型：{pack_kind}")

    return {
        "dry_run": True,
        "pack_kind": pk,
        "unit_id": unit_id,
        "suite_id": suite_name,
        "keys": planned_keys,
        "templates": templates,
        "missing_templates": missing_templates,
        "lock_conflicts": lock_conflicts,
        "llm_calls": llm_calls,
        "use_llm": bool(use_llm),
        "de_ai": bool(de_ai),
    }


def generate_pre_pack(
    conn: Any,
    unit_id: str,
    *,
    keys: list[str] | set[str] | None = None,
    force_overwrite_keys: set[str] | None = None,
    template_resolver: Callable[[str, str], Path] | None = None,
    llm_fn: Callable[..., dict[str, Any]] | None = None,
    de_ai: bool = True,
    blobs_root: Path | str | None = None,
    uploaded_by: str = "",
) -> dict[str, Any]:
    """脉冲 1（活动前备料包）：同源产出 plan / notice / 预填表头空白 signin & satisfaction_raw。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    pid = unit["project_id"]
    proj = _repo.get_project(conn, pid) or {}
    suite_name = str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME)
    profile = suites.suite_unit_profile(suite_name, unit_kind=str(unit.get("unit_kind") or "activity"))
    spec_map = {str(s["key"]): s for s in profile.get("deliverables") or [] if s.get("key")}
    facts = _repo.ensure_unit_facts(conn, unit_id)
    base_data = build_fill_data_from_facts(conn, unit_id, include_plan_materials=True)
    ctx_block = _series.build_series_context_block(conn, unit_id)
    forced = set(force_overwrite_keys or ())
    wanted = {str(k).strip() for k in keys if str(k).strip()} if keys else None
    _validate_pack_keys("pre_pack", wanted, {k for k, _, _ in _PRE_TARGETS})

    generated_list: list[dict[str, Any]] = []
    skipped_wps: list[str] = []
    skipped_missing: list[str] = []

    for dkey, tpl_field, llm_task in _PRE_TARGETS:
        if wanted is not None and dkey not in wanted:
            continue
        spec = spec_map.get(dkey)
        if not spec:
            continue
        if _is_wps_protected(conn, pid, unit_id, dkey, forced):
            skipped_wps.append(dkey)
            continue
        tpl_name = str(spec.get(tpl_field) or spec.get("template") or "")
        tpl_path = _resolve_template(suite_name, tpl_name, template_resolver)
        if tpl_path is None:
            skipped_missing.append(dkey)
            continue

        fill_data = dict(base_data)
        if llm_task:
            gen_fields = _call_llm_if_provided(llm_fn, llm_task, fill_data, context_block=ctx_block, de_ai=de_ai)
            if gen_fields:
                fill_data.update(gen_fields)
                if llm_task == "plan":
                    try:
                        _expand_plan_rows(fill_data, gen_fields)
                    except Exception as exc:
                        log.debug("展开计划书动态行跳过: %s", exc)
        export_name = str(spec.get("export_pattern") or f"{dkey}.docx").replace("{ext}", tpl_path.suffix.lower())
        res = _render_and_store(
            conn,
            project_id=pid,
            unit_id=unit_id,
            deliverable_key=dkey,
            tpl_path=tpl_path,
            export_name=export_name,
            fill_data=fill_data,
            facts=facts,
            blobs_root=blobs_root,
            uploaded_by=uploaded_by,
        )
        generated_list.append(res)

    return {
        "pack": "pre_pack",
        "unit_id": unit_id,
        "generated": generated_list,
        "skipped_wps_edited": skipped_wps,
        "skipped_missing_template": skipped_missing,
    }


def generate_post_pack(
    conn: Any,
    unit_id: str,
    *,
    keys: list[str] | set[str] | None = None,
    force_overwrite_keys: set[str] | None = None,
    template_resolver: Callable[[str, str], Path] | None = None,
    llm_fn: Callable[..., dict[str, Any]] | None = None,
    de_ai: bool = True,
    blobs_root: Path | str | None = None,
    uploaded_by: str = "",
) -> dict[str, Any]:
    """脉冲 2（活动后交差包）：严格不引用未核实计划拟购物资，同源生成 brief / supervision / summary。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    pid = unit["project_id"]
    proj = _repo.get_project(conn, pid) or {}
    suite_name = str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME)
    profile = suites.suite_unit_profile(suite_name, unit_kind=str(unit.get("unit_kind") or "activity"))
    spec_map = {str(s["key"]): s for s in profile.get("deliverables") or [] if s.get("key")}
    facts = _repo.ensure_unit_facts(conn, unit_id)

    # 时序红线：include_plan_materials=False
    base_data = build_fill_data_from_facts(conn, unit_id, include_plan_materials=False)
    ctx_block = _series.build_series_context_block(conn, unit_id)
    forced = set(force_overwrite_keys or ())
    wanted = {str(k).strip() for k in keys if str(k).strip()} if keys else None
    _validate_pack_keys("post_pack", wanted, {k for k, _, _, _ in _POST_TARGETS} | {"satisfaction_summary"})

    generated_list: list[dict[str, Any]] = []
    skipped_wps: list[str] = []
    skipped_missing: list[str] = []

    act_photos, mat_photos = select_unit_photos_for_doc(conn, unit_id, doc_key="brief")

    # 问题1：活动后生成简报/总结前，若既无活动内容（实到人数/亮点/随手记/满意度）又无活动照片，禁止生成
    needs_post_content = (wanted is None) or bool(wanted & {"brief", "summary"})
    if needs_post_content:
        notes = _repo.list_unit_notes(conn, unit_id) if hasattr(_repo, "list_unit_notes") else []
        highlights = [str(x).strip() for x in (facts.get("highlights") or []) if str(x).strip()]
        has_content = bool(
            facts.get("actual_count")
            or facts.get("questionnaire_count")
            or facts.get("satisfaction_score")
            or highlights
            or notes
        )
        if not has_content and not act_photos:
            raise ValueError("活动后缺少有效内容（实到人数/亮点/随手记）和活动照片，暂不允许生成简报和总结，请先补充后再试。")

    # 问题3：对齐项目书/计划书核心口径（地点/服务对象/项目要求）
    align_parts = []
    if proj.get("name"):
        align_parts.append(f"项目名称：{proj.get('name')}")
    if facts.get("location"):
        align_parts.append(f"计划/核定地点：{facts.get('location')}")
    if facts.get("target_audience"):
        align_parts.append(f"服务对象：{facts.get('target_audience')}")
    if facts.get("occurred_date"):
        align_parts.append(f"举办日期：{facts.get('occurred_date')}")
    if align_parts:
        align_block = "【项目与计划书对齐口径（严禁偏离场地/服务对象/上级主题）】\n" + "\n".join(align_parts)
        ctx_block = f"{align_block}\n\n{ctx_block}" if ctx_block else align_block

    if act_photos:
        base_data["图注"] = [p["caption"] for p in act_photos]
        for idx, p in enumerate(act_photos, start=1):
            base_data[f"图注_{idx}"] = p["caption"]
    if mat_photos:
        base_data["物资图注"] = [p["caption"] for p in mat_photos]
        for idx, p in enumerate(mat_photos, start=1):
            base_data[f"物资图注_{idx}"] = p["caption"]

    # 把 Blob 里的图片 materialize 到临时目录，交给 engine.fill.render 插图
    tmp_imgs: list[Path] = []
    images_map: dict[str, Path] = {}
    try:
        for idx, p in enumerate(act_photos, start=1):
            try:
                raw = _blobs.read_blob(p["blob_rel_path"], blobs_root=blobs_root)
            except Exception as exc:
                log.warning("读取活动配图缺失，已跳过 (%s): %s", p.get("blob_rel_path"), exc)
                continue
            ext = Path(p["orig_filename"]).suffix.lower() or ".jpg"
            fd, tname = tempfile.mkstemp(prefix=f"sw-img-{idx}-", suffix=ext)
            tp = Path(tname)
            tmp_imgs.append(tp)
            os.close(fd)
            tp.write_bytes(raw)
            images_map[f"图注_{idx}"] = tp
            images_map[f"活动图片_{idx}"] = tp
        for idx, p in enumerate(mat_photos, start=1):
            try:
                raw = _blobs.read_blob(p["blob_rel_path"], blobs_root=blobs_root)
            except Exception as exc:
                log.warning("读取物资配图缺失，已跳过 (%s): %s", p.get("blob_rel_path"), exc)
                continue
            ext = Path(p["orig_filename"]).suffix.lower() or ".jpg"
            fd, tname = tempfile.mkstemp(prefix=f"sw-mat-{idx}-", suffix=ext)
            tp = Path(tname)
            tmp_imgs.append(tp)
            os.close(fd)
            tp.write_bytes(raw)
            images_map[f"物资图注_{idx}"] = tp
            images_map[f"物资图片_{idx}"] = tp

        for dkey, tpl_field, llm_task, with_img in _POST_TARGETS:
            if wanted is not None and dkey not in wanted:
                continue
            spec = spec_map.get(dkey)
            if not spec:
                continue
            if _is_wps_protected(conn, pid, unit_id, dkey, forced):
                skipped_wps.append(dkey)
                continue
            tpl_name = str(spec.get(tpl_field) or spec.get("template") or "")
            tpl_path = _resolve_template(suite_name, tpl_name, template_resolver)
            if tpl_path is None:
                skipped_missing.append(dkey)
                continue

            fill_data = dict(base_data)
            fill_data.update(_call_llm_if_provided(llm_fn, llm_task, fill_data, context_block=ctx_block, de_ai=de_ai))
            export_name = str(spec.get("export_pattern") or f"{dkey}.docx").replace("{ext}", tpl_path.suffix.lower())
            res = _render_and_store(
                conn,
                project_id=pid,
                unit_id=unit_id,
                deliverable_key=dkey,
                tpl_path=tpl_path,
                export_name=export_name,
                fill_data=fill_data,
                facts=facts,
                images=images_map if with_img and images_map else None,
                blobs_root=blobs_root,
                uploaded_by=uploaded_by,
            )
            generated_list.append(res)
    finally:
        for tp in tmp_imgs:
            tp.unlink(missing_ok=True)

    # 2. 满意度测评汇总表（调用 v7 satisfaction 引擎：显式指定时无数据报错；全量 post_pack 仅在已有分值或明细时生成）
    explicit_sat = wanted is not None and "satisfaction_summary" in wanted
    sat_spec = spec_map.get("satisfaction_summary") if (wanted is None or explicit_sat) else None
    if sat_spec:
        if _is_wps_protected(conn, pid, unit_id, "satisfaction_summary", forced):
            skipped_wps.append("satisfaction_summary")
        else:
            sat_entries = _satisfaction.get_unit_satisfaction_entries(conn, unit_id)
            has_sat_data = bool(
                any(_satisfaction._score_of(e) is not None for e in sat_entries)
                or (facts.get("questionnaire_count") and facts.get("satisfaction_score") is not None)
            )
            if explicit_sat or has_sat_data:
                sat_res = _satisfaction.fill_unit_satisfaction_summary(
                    conn,
                    unit_id,
                    force="satisfaction_summary" in forced,
                    template_resolver=template_resolver,
                    blobs_root=blobs_root,
                    uploaded_by=uploaded_by,
                )
                generated_list.append(
                    {
                        "deliverable_key": "satisfaction_summary",
                        "asset_id": sat_res["asset"]["id"],
                        "filename": sat_res["filename"],
                        "deliverable": sat_res["deliverable"],
                    }
                )

    return {
        "pack": "post_pack",
        "unit_id": unit_id,
        "generated": generated_list,
        "skipped_wps_edited": skipped_wps,
        "skipped_missing_template": skipped_missing,
        "used_plan_materials": False,
        "selected_activity_photos": [p["asset_id"] for p in act_photos],
        "selected_material_photos": [p["asset_id"] for p in mat_photos],
    }


def generate_finance_pack(
    conn: Any,
    unit_id: str,
    *,
    keys: list[str] | set[str] | None = None,
    force_overwrite_keys: set[str] | None = None,
    template_resolver: Callable[[str, str], Path] | None = None,
    invoice_detail_template: Path | None = None,
    blobs_root: Path | str | None = None,
    uploaded_by: str = "",
) -> dict[str, Any]:
    """脉冲 3（后置报账包）：由 `v7_unit_expenses` 精确汇总并渲染决算表与发票明细表。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    pid = unit["project_id"]
    proj = _repo.get_project(conn, pid) or {}
    suite_name = str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME)
    profile = suites.suite_unit_profile(suite_name, unit_kind=str(unit.get("unit_kind") or "activity"))
    spec_map = {str(s["key"]): s for s in profile.get("deliverables") or [] if s.get("key")}
    expenses = _repo.list_unit_expenses(conn, unit_id)
    forced = set(force_overwrite_keys or ())
    wanted = {str(k).strip() for k in keys if str(k).strip()} if keys else None
    _validate_pack_keys("finance_pack", wanted, {"settlement", "invoice_detail", "reimbursement", "catalog"})

    total_amount = round(sum(float(e.get("amount") or 0.0) for e in expenses), 2)
    if expenses:
        _repo.update_unit_facts(conn, unit_id, {"settled_amount": total_amount}, updated_by=uploaded_by)
    facts = _repo.ensure_unit_facts(conn, unit_id)
    fill_data = build_fill_data_from_facts(conn, unit_id, include_plan_materials=False)
    fill_data["决算金额"] = f"{total_amount:.2f}"
    fill_data["合计金额"] = f"{total_amount:.2f}"
    fill_data["人民币大写"] = _rmb_upper_safe(total_amount)

    generated_list: list[dict[str, Any]] = []
    skipped_wps: list[str] = []
    skipped_missing: list[str] = []

    # 1. 决算表（settlement）
    s_spec = spec_map.get("settlement") if (wanted is None or "settlement" in wanted) else None
    if s_spec:
        if _is_wps_protected(conn, pid, unit_id, "settlement", forced):
            skipped_wps.append("settlement")
        else:
            tpl_path = _resolve_template(suite_name, str(s_spec.get("template") or "决算表.docx"), template_resolver)
            if tpl_path is None:
                skipped_missing.append("settlement")
            else:
                export_name = str(s_spec.get("export_pattern") or "08-决算表.docx").replace("{ext}", tpl_path.suffix.lower())
                expanded_tpl: Path | None = None
                use_tpl = tpl_path
                try:
                    if len(expenses) > 6 and tpl_path.suffix.lower() == ".docx":
                        fd_t, tmp_tpl_name = tempfile.mkstemp(prefix="sw-v7-settle-tpl-", suffix=".docx")
                        os.close(fd_t)
                        expanded_tpl = Path(tmp_tpl_name)
                        use_tpl = _expand_settlement_docx_rows(tpl_path, expanded_tpl, len(expenses))
                    generated_list.append(
                        _render_and_store(
                            conn,
                            project_id=pid,
                            unit_id=unit_id,
                            deliverable_key="settlement",
                            tpl_path=use_tpl,
                            export_name=export_name,
                            fill_data=fill_data,
                            facts=facts,
                            blobs_root=blobs_root,
                            uploaded_by=uploaded_by,
                        )
                    )
                finally:
                    if expanded_tpl is not None:
                        expanded_tpl.unlink(missing_ok=True)

    # 2. 发票明细表（复用 engine.invoice_report.render_detail）
    det_tpl = Path(invoice_detail_template) if invoice_detail_template else _inv_report.default_template()
    if (wanted is None or "invoice_detail" in wanted) and det_tpl.is_file() and expenses:
        if _is_wps_protected(conn, pid, unit_id, "invoice_detail", forced):
            skipped_wps.append("invoice_detail")
        else:
            inv_rows = [
                {
                    "date": str(e.get("invoice_date") or ""),
                    "invoice_no": str(e.get("invoice_no") or ""),
                    "merchant": str(e.get("merchant") or ""),
                    "item": str(e.get("item_name") or ""),
                    "amount": float(e.get("amount") or 0.0),
                    "parse_error": "",
                }
                for e in expenses
            ]
            fd, out_name = tempfile.mkstemp(prefix="sw-v7-invdet-", suffix=".xlsx")
            os.close(fd)
            out_path = Path(out_name)
            try:
                _inv_report.render_detail(inv_rows, out_path, template=det_tpl)
                asset, dlv = _blobs.store_generated_deliverable(
                    conn,
                    out_path.read_bytes(),
                    project_id=pid,
                    unit_id=unit_id,
                    deliverable_key="invoice_detail",
                    filename="发票明细表.xlsx",
                    media_kind="xlsx",
                    uploaded_by=uploaded_by,
                    extracted_meta={"collection_key": "invoices", "deliverable_key": "invoice_detail"},
                    based_on_facts_rev=int(facts.get("facts_rev") or 1),
                    facts_snapshot=_snapshot_of(facts),
                    blobs_root=blobs_root,
                )
                generated_list.append(
                    {"deliverable_key": "invoice_detail", "asset_id": asset["id"], "filename": "发票明细表.xlsx", "deliverable": dlv}
                )
            finally:
                out_path.unlink(missing_ok=True)
    elif (wanted is None or "invoice_detail" in wanted) and not det_tpl.is_file():
        skipped_missing.append("invoice_detail")

    # 3. 报销单（21-报销单.xlsx，自动填充金额明细、动态扩行与人民币大写）
    r_spec = spec_map.get("reimbursement") if (wanted is None or "reimbursement" in wanted) else None
    if r_spec and expenses:
        if _is_wps_protected(conn, pid, unit_id, "reimbursement", forced):
            skipped_wps.append("reimbursement")
        else:
            r_tpl = _resolve_template(suite_name, str(r_spec.get("template") or "报销单.xlsx"), template_resolver)
            if r_tpl is None or not r_tpl.is_file():
                skipped_missing.append("reimbursement")
            else:
                fd, r_out_name = tempfile.mkstemp(prefix="sw-v7-reimb-", suffix=".xlsx")
                os.close(fd)
                r_out_path = Path(r_out_name)
                try:
                    _render_reimbursement_xlsx(
                        r_tpl,
                        r_out_path,
                        dept_name=str(proj.get("short_name") or proj.get("name") or ""),
                        fill_date=str(facts.get("occurred_date") or ""),
                        expenses=expenses,
                        total_amount=total_amount,
                        rmb_upper=fill_data["人民币大写"],
                    )
                    r_fname = str(r_spec.get("export_pattern") or "21-报销单.xlsx").replace("{ext}", r_tpl.suffix.lower())
                    r_asset, r_dlv = _blobs.store_generated_deliverable(
                        conn,
                        r_out_path.read_bytes(),
                        project_id=pid,
                        unit_id=unit_id,
                        deliverable_key="reimbursement",
                        filename=r_fname,
                        media_kind="xlsx",
                        uploaded_by=uploaded_by,
                        extracted_meta={"collection_key": "invoices", "deliverable_key": "reimbursement"},
                        based_on_facts_rev=int(facts.get("facts_rev") or 1),
                        facts_snapshot=_snapshot_of(facts),
                        blobs_root=blobs_root,
                    )
                    generated_list.append(
                        {"deliverable_key": "reimbursement", "asset_id": r_asset["id"], "filename": r_fname, "deliverable": r_dlv}
                    )
                finally:
                    r_out_path.unlink(missing_ok=True)

    # 4. 活动目录（仅当调用方显式指定 keys=['catalog'] 时生成，避免影响默认 finance_pack 集合）
    if wanted is not None and "catalog" in wanted:
        if _is_wps_protected(conn, pid, unit_id, "catalog", forced):
            skipped_wps.append("catalog")
        else:
            cat_res = _catalog.generate_unit_catalog(
                conn,
                unit_id,
                force="catalog" in forced,
                save_as_deliverable=True,
                template_resolver=template_resolver,
                blobs_root=blobs_root,
                uploaded_by=uploaded_by,
            )
            generated_list.append(
                {
                    "deliverable_key": "catalog",
                    "asset_id": cat_res["asset"]["id"] if cat_res.get("asset") else None,
                    "filename": cat_res["filename"],
                    "deliverable": cat_res["deliverable"],
                }
            )

    return {
        "pack": "finance_pack",
        "unit_id": unit_id,
        "total_amount": total_amount,
        "generated": generated_list,
        "skipped_wps_edited": skipped_wps,
        "skipped_missing_template": skipped_missing,
    }


def _render_reimbursement_xlsx(
    template: Path,
    dst: Path,
    *,
    dept_name: str,
    fill_date: str,
    expenses: list[dict[str, Any]],
    total_amount: float,
    rmb_upper: str,
) -> None:
    """渲染报销单.xlsx（支持超过 6 条明细动态插行并修正合计公式与人民币大写）。"""
    import openpyxl

    wb = openpyxl.load_workbook(str(template))
    ws = wb.active
    for row in ws.iter_rows(min_row=1, max_row=5):
        for cell in row:
            if isinstance(cell.value, str):
                if "{{费用归属部门}}" in cell.value:
                    cell.value = cell.value.replace("{{费用归属部门}}", dept_name)
                if "{{填表日期}}" in cell.value:
                    cell.value = cell.value.replace("{{填表日期}}", fill_date)

    base_slots = 6
    start_row = 6
    total_row = 12
    upper_row = 13
    if len(expenses) > base_slots:
        extra = len(expenses) - base_slots
        # 先解绑并平移 total_row 及以下合并单元格，避免 openpyxl insert_rows 后新行成为 MergedCell
        to_shift = []
        for rng in list(ws.merged_cells.ranges):
            if rng.min_row >= total_row:
                to_shift.append((rng.min_row, rng.max_row, rng.min_col, rng.max_col))
                ws.unmerge_cells(str(rng))
        ws.insert_rows(total_row, amount=extra)
        for min_r, max_r, min_c, max_c in to_shift:
            ws.merge_cells(start_row=min_r + extra, end_row=max_r + extra, start_column=min_c, end_column=max_c)
        for i in range(extra):
            new_r = total_row + i
            ws.merge_cells(start_row=new_r, end_row=new_r, start_column=3, end_column=10)
        total_row += extra
        upper_row += extra

    data_rows = max(base_slots, len(expenses))
    for i in range(data_rows):
        r = start_row + i
        if i < len(expenses):
            e = expenses[i]
            cat = str(e.get("budget_category") or "活动物资费").strip()
            item = str(e.get("item_name") or "").strip()
            amt = round(float(e.get("amount") or 0.0), 2)
            note = str(e.get("invoice_no") or "").strip()
            ws.cell(row=r, column=1, value=cat)
            ws.cell(row=r, column=2, value=item)
            ws.cell(row=r, column=3, value=amt)
            if note:
                ws.cell(row=r, column=11, value=f"票号:{note}")
        else:
            ws.cell(row=r, column=2, value="")
            ws.cell(row=r, column=3, value="")

    last_data_row = start_row + data_rows - 1
    ws.cell(row=total_row, column=3, value=f"=SUM(C{start_row}:C{last_data_row})")
    # 同时写入可读的人民币大写（保留原有“合计金额”/“人民币大写”标签）
    ws.cell(row=upper_row, column=3, value=rmb_upper or _rmb_upper_safe(total_amount))

    dst.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(dst))
    wb.close()
