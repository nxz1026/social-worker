"""v7 连续小组（Series Group）与专业个案（Case）协同引擎。

解决 v6 把所有服务都当成失忆孤立单场活动的痛点：
- 小组父容器（group）绑定固定组员名单并级联到第 1..N 节（group_session）；
- 生成第 K 节或小组总总结时，自动注入前序分节日期、出勤率与现场速记递进摘要；
- 个案单元（case）聚合居民跟进记录，全量脱敏化名后一键套表生成个案档案包。
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable

from engine import fill as _fill
from engine import llm_guardrails as _guardrails
from engine import suites
from . import blob_store as _blobs
from . import db as _db
from . import repo as _repo


def create_group_with_sessions(
    conn: Any,
    *,
    project_id: str,
    title: str,
    session_count: int = 5,
    member_person_ids: list[int] | None = None,
    seq_start: int = 1,
    indicator_id: str | None = None,
    code_prefix: str = "",
    initial_facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """创建 1 个 `group` 父单元 + N 个 `group_session` 子单元，并级联固定组员名单。"""
    proj = _repo.get_project(conn, project_id)
    if proj is None:
        raise FileNotFoundError(f"项目不存在：{project_id}")
    pid = proj["id"]
    count = max(1, int(session_count or 1))
    members = [int(x) for x in (member_person_ids or [])]

    group = _repo.create_unit(
        conn,
        project_id=pid,
        title=title,
        unit_kind="group",
        indicator_id=indicator_id,
        seq_no=seq_start,
        code=f"{code_prefix}-G" if code_prefix else "",
        initial_facts=initial_facts,
        commit=False,
    )
    for m_id in members:
        _repo.upsert_participant(conn, group["id"], m_id, role="group_member", attended=True, commit=False)

    sessions: list[dict[str, Any]] = []
    for i in range(1, count + 1):
        sess = _repo.create_unit(
            conn,
            project_id=pid,
            title=f"{title}-第{i}节",
            unit_kind="group_session",
            indicator_id=indicator_id,
            parent_unit_id=group["id"],
            seq_no=seq_start + i,
            session_no=i,
            code=f"{code_prefix}-S{i:02d}" if code_prefix else "",
            commit=False,
        )
        for m_id in members:
            _repo.upsert_participant(conn, sess["id"], m_id, role="group_member", attended=True, commit=False)
        sessions.append(sess)

    conn.commit()
    return {"group": group, "sessions": sessions, "member_count": len(members)}


def sync_group_roster_to_sessions(conn: Any, group_unit_id: str) -> int:
    """将小组父容器的新增固定组员同步补录到各子节（不覆盖既有出勤状态）。"""
    group = _repo.get_unit(conn, group_unit_id)
    if group is None or group.get("unit_kind") != "group":
        raise ValueError(f"非小组父单元：{group_unit_id}")
    roster = _repo.list_participants(conn, group_unit_id)
    sessions = _repo.list_units(conn, group["project_id"], parent_unit_id=group_unit_id)

    added = 0
    for sess in sessions:
        existing_pids = {int(p["person_id"]) for p in _repo.list_participants(conn, sess["id"])}
        for member in roster:
            pid = int(member["person_id"])
            if pid not in existing_pids:
                _repo.upsert_participant(
                    conn,
                    sess["id"],
                    pid,
                    role=str(member.get("role") or "group_member"),
                    attended=True,
                    commit=False,
                )
                added += 1
    conn.commit()
    return added


def build_series_context_block(conn: Any, unit_id: str) -> str:
    """为小组分节或小组父容器生成跨节次递进上下文块，供 LLM 写作注入。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        return ""
    kind = str(unit.get("unit_kind") or "")
    if kind not in ("group", "group_session"):
        return ""

    if kind == "group_session":
        parent_id = unit.get("parent_unit_id")
        if not parent_id:
            return ""
        parent = _repo.get_unit(conn, parent_id)
        cur_no = int(unit.get("session_no") or 1)
        siblings = _repo.list_units(conn, unit["project_id"], parent_unit_id=parent_id)
        prior = [s for s in siblings if int(s.get("session_no") or 0) < cur_no]
        if not prior:
            return ""
        lines = [f"【所属小组】{parent['title'] if parent else ''}（当前为第 {cur_no} 节，以下为前序节次脉络）："]
        for s in prior:
            f = _repo.get_unit_facts(conn, s["id"]) or {}
            parts = _repo.list_participants(conn, s["id"])
            att = sum(1 for p in parts if p.get("attended"))
            notes = _repo.list_unit_notes(conn, s["id"])
            note_summary = "；".join(str(n.get("content") or "")[:80] for n in notes[-2:]) or "暂无速记"
            lines.append(
                f"- 第{s.get('session_no')}节（{f.get('occurred_date') or '未定日期'}）："
                f"出勤 {att}/{len(parts)} 人；要点：{note_summary}"
            )
        return "\n".join(lines)

    # kind == "group" 父容器：汇总全部子节与成员出勤率
    sessions = _repo.list_units(conn, unit["project_id"], parent_unit_id=unit["id"])
    roster = _repo.list_participants(conn, unit["id"])
    lines = [f"【小组汇总】{unit['title']}（共 {len(sessions)} 节，固定组员 {len(roster)} 人）："]
    att_by_person: dict[int, int] = {int(p["person_id"]): 0 for p in roster}
    for s in sessions:
        f = _repo.get_unit_facts(conn, s["id"]) or {}
        parts = _repo.list_participants(conn, s["id"])
        att_cnt = 0
        for p in parts:
            if p.get("attended"):
                att_cnt += 1
                pid = int(p["person_id"])
                if pid in att_by_person:
                    att_by_person[pid] += 1
        notes = _repo.list_unit_notes(conn, s["id"])
        note_summary = "；".join(str(n.get("content") or "")[:80] for n in notes[-2:]) or "暂无速记"
        lines.append(
            f"- 第{s.get('session_no')}节（{f.get('occurred_date') or '未定日期'}）："
            f"实到 {f.get('actual_count') if f.get('actual_count') is not None else att_cnt} 人；要点：{note_summary}"
        )
    if roster and sessions:
        avg_rate = round(sum(att_by_person.values()) / (len(roster) * len(sessions)) * 100, 1)
        lines.append(f"- 固定组员平均出席率：{avg_rate}%")
    return "\n".join(lines)


def anonymize_case_text(
    text: str,
    real_name: str,
    pseudonym: str,
    *,
    phone: str = "",
    address: str = "",
) -> str:
    """对个案文本进行全量匿名化：真名→化名（占位符防二次替换）、电话（含分隔符）/身份证脱敏、详细住址隐去。"""
    out = str(text or "")
    pseudo = str(pseudonym or "案主（化名）").strip() or "案主（化名）"
    rname = str(real_name or "").strip()
    token = "\u0000CASE_PSEUDO\u0000"
    if rname:
        out = out.replace(rname, token)
    if phone and len(str(phone).strip()) >= 7:
        pclean = re.sub(r"[-\s]+", "", str(phone).strip())
        out = out.replace(str(phone).strip(), "***")
        if pclean != str(phone).strip():
            out = out.replace(pclean, "***")
    if address and len(str(address).strip()) >= 4:
        out = out.replace(str(address).strip(), "本辖区")
    # 统一复用 inbox_pipeline.mask_high_risk_pii 覆盖手机号（含分隔符）、15/18 位身份证与银行卡
    from .inbox_pipeline import mask_high_risk_pii
    out = mask_high_risk_pii(out)
    if rname:
        out = out.replace(token, pseudo)
    return out


def _table_exists(conn: Any, table_name: str) -> bool:
    if _db.is_sqlite(conn):
        chk = _db.fetchone_dict(
            conn, "SELECT name FROM sqlite_master WHERE type='table' AND name=%s", (table_name,)
        )
        return bool(chk)
    chk = _db.fetchone_dict(conn, "SELECT to_regclass(%s) AS tbl", (f"public.{table_name}",))
    return bool(chk and chk.get("tbl"))


def _load_person_context(conn: Any, person_id: int | None) -> tuple[str, str, str, list[dict[str, Any]]]:
    """若库内存在 `people` / `person_notes` 表且关联了案主，读取姓名/电话/住址与历史互动记录（PG 用 to_regclass 避免事务中断）。"""
    if not person_id:
        return "", "", "", []
    real_name = ""
    phone = ""
    address = ""
    notes: list[dict[str, Any]] = []
    if _table_exists(conn, "people"):
        cols_row = _db.fetchone_dict(conn, "SELECT * FROM people WHERE id = %s", (int(person_id),))
        if cols_row:
            real_name = str(cols_row.get("name") or "")
            phone = str(cols_row.get("phone") or "")
            address = str(cols_row.get("address_detail") or "")
    if _table_exists(conn, "person_notes"):
        notes = _db.fetchall_dict(
            conn,
            "SELECT noted_at, content FROM person_notes WHERE person_id = %s ORDER BY noted_at, id",
            (int(person_id),),
        )
    return real_name, phone, address, notes


def generate_case_deliverables(
    conn: Any,
    case_unit_id: str,
    *,
    keys: list[str] | None = None,
    force_overwrite_keys: set[str] | None = None,
    template_resolver: Callable[[str, str], Path] | None = None,
    blobs_root: Path | str | None = None,
) -> dict[str, Any]:
    """聚合个案单元与关联居民的跟进记录，脱敏化名后套表渲染个案交付物。"""
    unit = _repo.get_unit(conn, case_unit_id)
    if unit is None:
        raise FileNotFoundError(f"个案单元不存在：{case_unit_id}")
    if unit.get("unit_kind") != "case":
        raise ValueError(f"单元 {case_unit_id} 不是 case 类型")

    proj = _repo.get_project(conn, unit["project_id"])
    suite_name = str((proj or {}).get("suite_id") or suites.DEFAULT_SUITE_NAME)
    facts = _repo.ensure_unit_facts(conn, case_unit_id)
    pseudonym = str(unit.get("case_pseudonym") or "案主（化名）").strip()
    real_name, phone, address, person_notes = _load_person_context(conn, unit.get("case_person_id"))
    unit_notes = _repo.list_unit_notes(conn, case_unit_id)

    timeline_entries: list[str] = []
    for pn in person_notes:
        text = anonymize_case_text(str(pn.get("content") or ""), real_name, pseudonym, phone=phone, address=address)
        if text.strip():
            timeline_entries.append(f"{pn.get('noted_at') or ''}：{text}")
    for un in unit_notes:
        text = anonymize_case_text(str(un.get("content") or ""), real_name, pseudonym, phone=phone, address=address)
        if text.strip():
            timeline_entries.append(f"{str(un.get('created_at') or '')[:10]}：{text}")

    fill_data: dict[str, Any] = {
        "项目名称": (proj or {}).get("name") or "",
        "案主化名": pseudonym,
        "个案编号": unit.get("code") or "",
        "个案标题": anonymize_case_text(unit.get("title") or "", real_name, pseudonym, phone=phone, address=address),
        "跟进社工": facts.get("worker_names") or (proj or {}).get("worker_names") or "",
        "项目负责人": facts.get("leader_name") or (proj or {}).get("leader_name") or "",
        "服务日期": facts.get("occurred_date") or "",
        "跟进记录": "\n".join(timeline_entries),
        "过程记录": "\n".join(timeline_entries),
        "核心亮点": "\n".join(
            anonymize_case_text(str(h), real_name, pseudonym, phone=phone, address=address)
            for h in (facts.get("highlights") or [])
        ),
    }

    profile = suites.suite_unit_profile(suite_name, unit_kind="case")
    specs = list(profile.get("deliverables") or [])
    wanted = set(keys) if keys else None
    forced = set(force_overwrite_keys or ())
    existing_dlvs = {
        str(d["deliverable_key"]): d
        for d in _repo.list_deliverables(conn, unit["project_id"], unit_id=case_unit_id)
    }
    rendered: list[dict[str, Any]] = []
    skipped: list[str] = []
    skipped_locked: list[str] = []

    for spec in specs:
        dkey = str(spec.get("key") or "")
        if not dkey or (wanted is not None and dkey not in wanted):
            continue
        if spec.get("kind") == "asset_collection":
            continue
        cur_dlv = existing_dlvs.get(dkey)
        if cur_dlv and str(cur_dlv.get("source") or "") == "wps_edited" and dkey not in forced:
            skipped_locked.append(dkey)
            continue
        tpl_name = str(spec.get("template") or "")
        tpl_path: Path | None = None
        if template_resolver is not None:
            tpl_path = template_resolver(suite_name, tpl_name)
        else:
            try:
                tpl_path = suites.find_template(Path(tpl_name).stem, suite=suite_name)
            except Exception:
                tpl_path = None
        if tpl_path is None or not Path(tpl_path).is_file():
            skipped.append(dkey)
            continue

        export_name = str(spec.get("export_pattern") or f"{dkey}.docx").replace("{ext}", Path(tpl_path).suffix.lower())
        fd, out_name = tempfile.mkstemp(prefix=f"sw-case-{dkey}-", suffix=Path(tpl_path).suffix.lower())
        os.close(fd)
        out_path = Path(out_name)
        try:
            _fill.render(Path(tpl_path), out_path, fill_data)
            asset, dlv = _blobs.store_generated_deliverable(
                conn,
                out_path.read_bytes(),
                project_id=unit["project_id"],
                unit_id=case_unit_id,
                deliverable_key=dkey,
                filename=export_name,
                media_kind="docx",
                extracted_meta={"deliverable_key": dkey, "anonymized": True},
                based_on_facts_rev=int(facts.get("facts_rev") or 1),
                facts_snapshot={"pseudonym": pseudonym, "note_count": len(timeline_entries)},
                blobs_root=blobs_root,
            )
            rendered.append({"deliverable_key": dkey, "asset_id": asset["id"], "deliverable": dlv})
        finally:
            out_path.unlink(missing_ok=True)

    return {
        "unit_id": case_unit_id,
        "rendered": rendered,
        "skipped_missing_template": skipped,
        "skipped_wps_edited": skipped_locked,
        "fill_data": fill_data,
    }


def add_group_session(
    conn: Any,
    group_unit_id: str,
    *,
    title: str = "",
    occurred_date: str = "",
) -> dict[str, Any]:
    """为连续小组动态新增一节 group_session 并自动同步固定组员名单。"""
    group = _repo.get_unit(conn, group_unit_id)
    if group is None or group.get("unit_kind") != "group":
        raise ValueError("仅支持向连续小组（group）新增节次")
    pid = group["project_id"]
    siblings = [u for u in _repo.list_units(conn, pid, parent_unit_id=group_unit_id) if u.get("unit_kind") == "group_session"]
    next_session_no = max((int(s.get("session_no") or 0) for s in siblings), default=0) + 1
    all_units = _repo.list_units(conn, pid)
    next_seq = max((int(u.get("seq_no") or 0) for u in all_units), default=0) + 1
    s_title = str(title or "").strip() or f"{group.get('title') or '小组'}·第{next_session_no}节"
    init_facts = {"occurred_date": str(occurred_date).strip()} if str(occurred_date or "").strip() else None
    base_members = _repo.list_participants(conn, group_unit_id)
    try:
        sess = _repo.create_unit(
            conn,
            project_id=pid,
            title=s_title,
            unit_kind="group_session",
            indicator_id=group.get("indicator_id"),
            parent_unit_id=group_unit_id,
            seq_no=next_seq,
            session_no=next_session_no,
            initial_facts=init_facts,
            commit=False,
        )
        synced = 0
        for p in base_members:
            _repo.upsert_participant(
                conn, sess["id"], int(p["person_id"]),
                role=str(p.get("role") or "group_member"), attended=False, note="", commit=False,
            )
            synced += 1
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    return {"session": sess, "synced_members": synced}


def build_group_attendance_matrix(conn: Any, group_unit_id: str) -> dict[str, Any]:
    """构建连续小组「固定组员 × 各节次」考勤矩阵与平均出席率。"""
    group = _repo.get_unit(conn, group_unit_id)
    if group is None or group.get("unit_kind") != "group":
        raise ValueError("目标不是连续小组（group）")
    pid = group["project_id"]
    sessions = sorted(
        [u for u in _repo.list_units(conn, pid, parent_unit_id=group_unit_id) if u.get("unit_kind") == "group_session"],
        key=lambda x: (int(x.get("session_no") or 0), int(x.get("seq_no") or 0)),
    )
    base_members = _repo.list_participants(conn, group_unit_id)
    member_ids: list[int] = [int(m["person_id"]) for m in base_members]
    member_names: dict[int, str] = {}
    sess_att: dict[str, dict[int, bool]] = {}
    for s in sessions:
        ps = _repo.list_participants(conn, s["id"])
        sess_att[s["id"]] = {int(p["person_id"]): bool(p.get("attended")) for p in ps}
        for p in ps:
            mid = int(p["person_id"])
            if mid not in member_ids:
                member_ids.append(mid)
    if _table_exists(conn, "people") and member_ids:
        for mid in member_ids:
            row = _db.fetchone_dict(conn, "SELECT name FROM people WHERE id = %s", (mid,))
            member_names[mid] = str((row or {}).get("name") or f"组员#{mid}")
    else:
        for mid in member_ids:
            member_names[mid] = f"组员#{mid}"

    matrix: list[dict[str, Any]] = []
    total_cells = 0
    present_cells = 0
    for mid in member_ids:
        marks: list[bool] = []
        for s in sessions:
            att = bool(sess_att.get(s["id"], {}).get(mid, False))
            marks.append(att)
            total_cells += 1
            if att:
                present_cells += 1
        rate = round(sum(1 for x in marks if x) / len(marks) * 100, 1) if marks else 0.0
        matrix.append({
            "person_id": mid,
            "name": member_names.get(mid, f"组员#{mid}"),
            "marks": marks,
            "present_count": sum(1 for x in marks if x),
            "attendance_rate": rate,
        })

    avg_rate = round(present_cells / total_cells * 100, 1) if total_cells > 0 else 0.0
    return {
        "group_unit_id": group_unit_id,
        "group_title": group.get("title") or "",
        "sessions": [
            {"id": s["id"], "session_no": int(s.get("session_no") or 0), "title": s.get("title") or ""}
            for s in sessions
        ],
        "members": [{"person_id": m["person_id"], "name": m["name"]} for m in matrix],
        "matrix": matrix,
        "avg_attendance_rate": avg_rate,
    }


def render_group_attendance_xlsx(matrix_data: dict[str, Any]) -> bytes:
    """将小组考勤矩阵导出为 Excel 字节。"""
    import io
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "小组考勤矩阵"
    title = str(matrix_data.get("group_title") or "连续小组")
    sessions = list(matrix_data.get("sessions") or [])
    ws.append([f"{title} · 固定组员出勤汇总表"])
    ws.append([f"平均出席率：{matrix_data.get('avg_attendance_rate', 0)}%"])
    ws.append([])
    header = ["组员姓名"] + [f"第{s.get('session_no') or i+1}节" for i, s in enumerate(sessions)] + ["出席节数", "出席率"]
    ws.append(header)
    for row in matrix_data.get("matrix") or []:
        marks = ["✓" if m else "—" for m in (row.get("marks") or [])]
        ws.append([row.get("name") or "", *marks, row.get("present_count", 0), f"{row.get('attendance_rate', 0)}%"])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()
