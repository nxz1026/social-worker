"""v7 项目阶段性 Word/Excel 汇报自动起草引擎（季度/中期/结项汇报、进度管理表、媒体宣传清单）。

严格区分服务单元类型（activity / group / group_session / case）：
- 保密个案（case）仅计例数，严禁输出案主姓名/详情正文；
- 小组父单元（group）与分节（group_session）避免重复统计；
- 财务口径自动合并活动支出（v7_unit_expenses）与项目公共非活动支出（v7_project_expenses）。
"""
from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path
from typing import Any

from . import blob_store as _blobs
from . import db as _db
from . import ledger as _ledger
from . import repo as _repo

REPORT_SPECS: dict[str, dict[str, str]] = {
    "quarterly": {"label": "项目季度工作汇报", "ext": ".docx", "deliverable_key": "proj_quarterly", "export_dir": "报告"},
    "midterm": {"label": "项目中期自评报告", "ext": ".docx", "deliverable_key": "proj_self_eval", "export_dir": "报告"},
    "final": {"label": "项目结项自评报告", "ext": ".docx", "deliverable_key": "proj_self_eval", "export_dir": "报告"},
    "progress_table": {"label": "项目进度管理表", "ext": ".xlsx", "deliverable_key": "proj_progress", "export_dir": "报告"},
    "media_list": {"label": "媒体宣传信息清单", "ext": ".xlsx", "deliverable_key": "proj_media", "export_dir": "报告"},
}

_STAGE_LABEL = {
    "draft": "草稿",
    "submitted": "待审阅",
    "approved": "已通过",
    "changes_requested": "待修改",
}


def _collect_filtered_units(
    conn: Any,
    project_id: str,
    *,
    date_start: str | None = None,
    date_end: str | None = None,
) -> list[dict[str, Any]]:
    ds = str(date_start or "").strip()
    de = str(date_end or "").strip()
    rows: list[dict[str, Any]] = []
    for u in _repo.list_units(conn, project_id):
        facts = _repo.get_unit_facts(conn, u["id"]) or {}
        occ = str(facts.get("occurred_date") or "").strip()
        if ds or de:
            if not occ:
                continue
            if ds and occ < ds:
                continue
            if de and occ > de:
                continue
        expenses = _repo.list_unit_expenses(conn, u["id"])
        dlvs = _repo.list_deliverables(conn, project_id, unit_id=u["id"])
        rows.append({
            "unit": u,
            "facts": facts,
            "occurred_date": occ,
            "actual_count": int(facts.get("actual_count") or 0),
            "volunteer_count": int(facts.get("volunteer_count") or 0),
            "satisfaction_score": facts.get("satisfaction_score"),
            "highlights": list(facts.get("highlights") or []),
            "expense_sum": round(sum(float(e.get("amount") or 0.0) for e in expenses), 2),
            "dlv_count": sum(1 for d in dlvs if d.get("current_asset_id")),
        })
    return rows


def _render_docx_report(
    proj: dict[str, Any],
    led: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    report_title: str,
    range_label: str,
) -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading(report_title, level=0)
    doc.add_paragraph(f"项目名称：{proj.get('name') or proj.get('slug')}")
    doc.add_paragraph(f"统计周期：{range_label}")
    doc.add_paragraph(f"生成日期：{datetime.now().strftime('%Y-%m-%d')}")
    if proj.get("funder"):
        doc.add_paragraph(f"购买方 / 资助方：{proj.get('funder')}")
    if proj.get("leader_name"):
        doc.add_paragraph(f"项目负责人：{proj.get('leader_name')}")

    # 区分活动 / 小组 / 个案统计口径（若筛选后有分节但父小组无开展日期，仍按 parent_unit_id 计小组数）
    act_rows = [r for r in rows if r["unit"].get("unit_kind") == "activity"]
    grp_containers = [r for r in rows if r["unit"].get("unit_kind") == "group"]
    grp_sessions = [r for r in rows if r["unit"].get("unit_kind") == "group_session"]
    case_rows = [r for r in rows if r["unit"].get("unit_kind") == "case"]
    grp_ids = {str(r["unit"].get("id") or "") for r in grp_containers}
    grp_ids.update(str(r["unit"].get("parent_unit_id") or "") for r in grp_sessions if r["unit"].get("parent_unit_id"))
    grp_ids.discard("")
    grp_count = max(len(grp_containers), len(grp_ids))

    total_people = sum(r["actual_count"] for r in act_rows + grp_sessions)
    total_vols = sum(r["volunteer_count"] for r in act_rows + grp_sessions)

    doc.add_heading("一、执行概况", level=1)
    doc.add_paragraph(
        f"本周期共开展社区活动 {len(act_rows)} 场，连续小组 {grp_count} 组（{len(grp_sessions)} 节），"
        f"个案服务 {len(case_rows)} 例（按社工保密伦理仅统计例数，不展示案主个人信息）。"
        f"累计直接服务 {total_people} 人次，联动志愿者 {total_vols} 人次。"
    )

    doc.add_heading("二、量化指标达成情况", level=1)
    ind_list = led.get("indicators") or []
    if ind_list:
        tbl = doc.add_table(rows=1, cols=5)
        headers = ["指标名称", "目标场次", "已完成/已过审", "目标人次", "实到人次"]
        for i, h in enumerate(headers):
            tbl.cell(0, i).text = h
        for ind in ind_list:
            rc = tbl.add_row().cells
            rc[0].text = str(ind.get("name") or "")
            rc[1].text = str(ind.get("target_units") or 0)
            rc[2].text = f"{ind.get('created_units', 0)} / {ind.get('approved_units', 0)}"
            rc[3].text = str(ind.get("target_people") or 0)
            rc[4].text = str(ind.get("actual_people") or 0)
    else:
        doc.add_paragraph("暂未录入量化指标表。")

    doc.add_heading("三、服务活动明细（不含保密个案）", level=1)
    display_rows = act_rows + grp_sessions
    if display_rows:
        tbl = doc.add_table(rows=1, cols=5)
        for i, h in enumerate(["日期", "类型", "标题", "实到人数", "审阅状态"]):
            tbl.cell(0, i).text = h
        for r in display_rows:
            rc = tbl.add_row().cells
            rc[0].text = r["occurred_date"] or "待定"
            rc[1].text = "小组节次" if r["unit"].get("unit_kind") == "group_session" else "社区活动"
            rc[2].text = str(r["unit"].get("title") or "")
            rc[3].text = str(r["actual_count"])
            rc[4].text = _STAGE_LABEL.get(str(r["unit"].get("workflow_stage") or "draft"), "草稿")
    else:
        doc.add_paragraph("本周期暂无符合条件的服务活动记录。")

    doc.add_heading("四、预算执行概况（含项目公共支出）", level=1)
    total_budget = float(led.get("total_budget") or 0.0)
    total_spent = float(led.get("total_spent") or 0.0)
    rate = round(total_spent / total_budget * 100, 1) if total_budget > 0 else 0.0
    doc.add_paragraph(f"项目总预算 {total_budget:.2f} 元，累计已发生支出 {total_spent:.2f} 元，综合执行率 {rate:.1f}%。")
    blines = led.get("budget_lines") or []
    if blines:
        tbl = doc.add_table(rows=1, cols=4)
        for i, h in enumerate(["预算科目", "核定预算（元）", "已发生（元）", "执行率"]):
            tbl.cell(0, i).text = h
        for b in blines:
            rc = tbl.add_row().cells
            rc[0].text = str(b.get("category") or "")
            rc[1].text = f"{float(b.get('planned_amount') or 0.0):.2f}"
            rc[2].text = f"{float(b.get('spent_amount') or 0.0):.2f}"
            rc[3].text = f"{float(b.get('execution_rate') or 0.0):.1f}%"

    doc.add_heading("五、阶段亮点与下一步计划", level=1)
    hl_items: list[str] = []
    for r in display_rows:
        for h in r["highlights"]:
            txt = str(h or "").strip()
            if txt and txt not in hl_items:
                hl_items.append(txt)
    if hl_items:
        for h in hl_items[:12]:
            doc.add_paragraph(f"• {h}")
    else:
        doc.add_paragraph("（待补充本周期典型服务亮点与居民反馈）")
    doc.add_paragraph("下一步将围绕未完成指标按周推进活动落地，并及时完成票据核对与归档。")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _render_xlsx_report(
    proj: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    report_kind: str,
    report_title: str,
) -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "进度管理表" if report_kind == "progress_table" else "媒体宣传清单"
    ws.append([report_title])
    ws.append([f"项目：{proj.get('name') or proj.get('slug')}", f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"])
    ws.append([])

    if report_kind == "progress_table":
        ws.append(["序号", "类型", "标题", "开展日期", "实到人次", "志愿者", "支出(元)", "已归档文件数", "状态"])
        for idx, r in enumerate(rows, start=1):
            u = r["unit"]
            uk = u.get("unit_kind") or "activity"
            ws.append([
                idx,
                {"activity": "社区活动", "group": "连续小组", "group_session": "小组节次", "case": "个案（保密）"}.get(uk, uk),
                "个案服务（保密）" if uk == "case" else str(u.get("title") or ""),
                r["occurred_date"] or "待定",
                r["actual_count"],
                r["volunteer_count"],
                r["expense_sum"],
                r["dlv_count"],
                _STAGE_LABEL.get(str(u.get("workflow_stage") or "draft"), "草稿"),
            ])
    else:
        ws.append(["序号", "发布/活动日期", "活动主题", "核心亮点/宣传摘要", "发布渠道", "备注"])
        seq = 1
        for r in rows:
            if r["unit"].get("unit_kind") == "case":
                continue
            hl = "；".join(str(x) for x in r["highlights"][:2]) if r["highlights"] else "（待补宣传链接与阅读量）"
            ws.append([seq, r["occurred_date"] or "待定", str(r["unit"].get("title") or ""), hl, "待填", ""])
            seq += 1

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def generate_stage_report(
    conn: Any,
    project_id: str,
    report_kind: str,
    *,
    date_start: str | None = None,
    date_end: str | None = None,
    title: str = "",
    blobs_root: Path | str | None = None,
    uploaded_by: str = "",
    save_as_deliverable: bool = True,
) -> dict[str, Any]:
    spec = REPORT_SPECS.get(str(report_kind or "").strip())
    if not spec:
        raise ValueError(f"不支持的汇报类型：{report_kind}（可选：{', '.join(REPORT_SPECS.keys())}）")
    proj = _repo.get_project(conn, project_id)
    if proj is None:
        raise FileNotFoundError(f"项目不存在：{project_id}")
    pid = proj["id"]

    rows = _collect_filtered_units(conn, pid, date_start=date_start, date_end=date_end)
    led = _ledger.project_ledger(conn, pid)
    p_short = str(proj.get("short_name") or proj.get("slug") or proj.get("name") or "项目")
    range_label = (
        f"{date_start or proj.get('period_start') or '起始'} 至 {date_end or proj.get('period_end') or '至今'}"
    )
    report_title = str(title or "").strip() or f"{p_short} · {spec['label']}"
    ext = spec["ext"]
    safe_short = "".join(ch for ch in p_short if ch not in '\\/:*?"<>|\r\n').strip() or "项目"
    filename = f"{safe_short}-{spec['label']}{ext}"

    if ext == ".docx":
        data = _render_docx_report(proj, led, rows, report_title=report_title, range_label=range_label)
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        media_kind = "docx"
    else:
        data = _render_xlsx_report(proj, rows, report_kind=report_kind, report_title=report_title)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        media_kind = "xlsx"

    asset_id = ""
    skipped_wps_edited = False
    if save_as_deliverable:
        existing_dlv = _repo.get_deliverable(conn, pid, spec["deliverable_key"], unit_id=None)
        if existing_dlv and existing_dlv.get("source") == "wps_edited":
            skipped_wps_edited = True
        else:
            asset, _dlv = _blobs.store_generated_deliverable(
                conn,
                data,
                project_id=pid,
                unit_id=None,
                deliverable_key=spec["deliverable_key"],
                filename=filename,
                mime_type=mime,
                media_kind=media_kind,
                uploaded_by=uploaded_by,
                extracted_meta={"export_dir": spec["export_dir"], "deliverable_key": spec["deliverable_key"]},
                blobs_root=blobs_root,
            )
            asset_id = asset["id"]

    return {
        "filename": filename,
        "media_type": mime,
        "data": data,
        "asset_id": asset_id,
        "deliverable_key": spec["deliverable_key"],
        "unit_count": len(rows),
        "skipped_wps_edited": skipped_wps_edited,
    }
