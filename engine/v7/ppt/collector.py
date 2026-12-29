"""PPT 4 层框架 · 第 1 层：确定性素材采集。

从项目库中按时间范围 + 已开展硬校验双过滤活动，输出结构稳定的素材字典。
全流程纯代码 0 Token；可选从已生成的 brief / summary .docx 资产中静默提取
简报摘录与内嵌图片，任何异常都不阻塞采集。
"""
from __future__ import annotations

import io
import logging
import re
import zipfile
from pathlib import Path
from typing import Any

from engine.v7 import repo as _repo

log = logging.getLogger("social-work.v7.ppt.collector")

_MAX_BRIEF_EXCERPT_CHARS = 600
_MAX_BRIEF_IMAGES = 2
_MIN_DOCX_IMAGE_BYTES = 5000
_RASTER_EXTS = (".jpg", ".jpeg", ".png", ".webp")
_DIRTY_LOCATIONS = {"地点待定", "待补", "待补地点", "待定", "暂无", "无", "-", "—"}
_HERO_TITLE_KEYWORDS = ("营造", "改造", "共治")
_PHOTO_DEMOTE_KEYWORDS = ("签到表", "签字表", "signin", "sign_in", "物资实物照", "签字笔", "劳保手套", "反光背心", "宣传横幅", "横幅")
_PHOTO_PREFER_KEYWORDS = ("合影", "集体", "集市", "心愿", "现场", "议事", "劝导", "改造", "对比", "提示牌", "调研")


def _photo_rank(photo: dict[str, Any]) -> tuple[int, str]:
    name = str(photo.get("orig_filename") or "").lower()
    if any(k in name for k in _PHOTO_DEMOTE_KEYWORDS):
        return (2, name)
    if any(k in name for k in _PHOTO_PREFER_KEYWORDS):
        return (0, name)
    return (1, name)


def _clean_location(loc: str) -> str:
    s = str(loc or "").strip()
    if not s or s in _DIRTY_LOCATIONS:
        return ""
    if s.endswith("：") or s.endswith(":"):
        return ""
    return s


def _is_dirty_stub_or_header(line: str, title: str = "") -> bool:
    s = str(line or "").strip()
    if not s:
        return True
    # Obsidian / Markdown 索引桩
    if (
        re.match(r"^#{1,3}\s*\d{2}\s*[-_]", s)
        or "类型：" in s
        or "原件：" in s
        or "[[" in s
        or "]]" in s
        or re.match(r"^##\s*摘要", s)
        or re.search(r"大小[：:]\s*[\d.]+\s*(?:KB|MB|GB|B)", s, re.I)
        or re.search(r"修改[：:]\s*\d{4}-\d{2}-\d{2}", s)
    ):
        return True
    # Word 简报抬头/日期/机构落款/空小标题
    if re.fullmatch(r"(?:项目)?(?:活动)?服务简报|简报|活动简报|项目简报|具体过程|活动过程|活动背景|活动成效|成效亮点|下一步计划", s):
        return True
    if len(s) <= 45 and re.search(r"(?:项目)?服务简报$|活动简报$", s):
        return True
    if "社会工作服务中心" in s and re.search(r"\d{4}年\d{1,2}月\d{1,2}日|\d{4}-\d{1,2}-\d{1,2}", s) and len(s) <= 80:
        return True
    if re.fullmatch(r"[\d年月日\-\s/：:]+", s):
        return True
    # 仅重复标题或空泛套话
    norm_s = re.sub(r"[\s（）()\-—·、，。]", "", s)
    norm_t = re.sub(r"[\s（）()\-—·、，。]", "", str(title or ""))
    if norm_t and norm_s == norm_t:
        return True
    if norm_t and norm_s == f"{norm_t}顺利开展居民积极参与":
        return True
    if re.fullmatch(r".{0,24}顺利开展[，,]?居民积极参与[。！!]?", s):
        return True
    return False


def _clean_text_list(items: list[str], *, title: str = "") -> list[str]:
    out: list[str] = []
    for raw in items:
        for line in str(raw or "").replace("\r", "\n").split("\n"):
            s = line.strip()
            if not s or _is_dirty_stub_or_header(s, title=title):
                continue
            out.append(s)
    return out


def _sanitize_brief_excerpt(text: str, *, title: str = "") -> str:
    cleaned = _clean_text_list([text], title=title)
    if not cleaned:
        return ""
    joined = "\n".join(cleaned)
    return joined[:_MAX_BRIEF_EXCERPT_CHARS]


def _is_unit_conducted(
    facts: dict[str, Any],
    notes: list[dict[str, Any]],
    photos: list[dict[str, Any]],
    expenses: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    unit: dict[str, Any],
) -> bool:
    if int(facts.get("actual_count") or 0) > 0:
        return True
    if notes or photos or expenses:
        return True
    for d in deliverables:
        if d.get("deliverable_key") in ("brief", "summary") and d.get("current_asset_id"):
            return True
    if str(unit.get("workflow_state") or "").lower() in ("submitted", "approved"):
        return True
    return False


def _extract_docx_text(raw: bytes, *, title: str = "") -> str:
    try:
        from docx import Document

        doc = Document(io.BytesIO(raw))
        parts = [str(p.text or "").strip() for p in doc.paragraphs]
        text = "\n".join(x for x in parts if x)
        return _sanitize_brief_excerpt(text, title=title)
    except Exception as exc:  # noqa: BLE001 - 任何异常静默跳过
        log.debug("解析 docx 简报正文失败，静默跳过：%s", exc)
        return ""


def _extract_docx_image_entries(raw: bytes) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = sorted(
                n for n in zf.namelist()
                if n.startswith("word/media/")
                and not n.endswith("/")
                and n.lower().endswith(_RASTER_EXTS)
            )
            for name in names:
                try:
                    from engine.limits import read_zip_member_bounded
                    blob = read_zip_member_bounded(zf, name)
                except Exception:  # noqa: BLE001
                    continue
                if blob and len(blob) >= _MIN_DOCX_IMAGE_BYTES:
                    out.append((name, blob))
                if len(out) >= _MAX_BRIEF_IMAGES:
                    break
    except Exception as exc:  # noqa: BLE001 - 任何异常静默跳过
        log.debug("提取 docx 内嵌图片失败，静默跳过：%s", exc)
    return out


def _extract_docx_images(raw: bytes) -> list[bytes]:
    return [blob for _name, blob in _extract_docx_image_entries(raw)]


def _extract_brief_from_deliverables(
    conn: Any,
    deliverables: list[dict[str, Any]],
    blobs_root: Path | str | None,
    *,
    title: str = "",
) -> tuple[str, list[bytes], list[dict[str, Any]]]:
    if blobs_root is None or not deliverables:
        return "", [], []
    from engine.v7 import blob_store as _blobs

    ordered = sorted(
        deliverables,
        key=lambda d: 0 if str(d.get("deliverable_key") or "") == "brief" else 1,
    )
    for d in ordered:
        if d.get("deliverable_key") not in ("brief", "summary"):
            continue
        asset_id = str(d.get("current_asset_id") or "").strip()
        if not asset_id:
            continue
        try:
            asset = _blobs.get_asset(conn, asset_id)
            if not asset:
                continue
            rel = str(asset.get("blob_rel_path") or "").strip()
            if not rel:
                continue
            orig_name = str(asset.get("orig_filename") or Path(rel).name).strip()
            raw = _blobs.read_blob(rel, blobs_root=blobs_root)
            excerpt = _extract_docx_text(raw, title=title)
            entries = _extract_docx_image_entries(raw)
            images = [blob for _member, blob in entries]
            photo_refs = [
                {
                    "blob_rel_path": rel,
                    "docx_member": member,
                    "orig_filename": f"{orig_name}#{Path(member).name}",
                    "source": "brief_docx",
                }
                for member, _blob in entries
            ]
            if excerpt or photo_refs:
                return excerpt, images, photo_refs
        except Exception as exc:  # noqa: BLE001 - 静默跳过
            log.debug("读取交付物 docx 资产失败 (%s)，静默跳过：%s", asset_id, exc)
            continue
    return "", [], []


def _match_unit_indicator(unit: dict[str, Any], indicators: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not indicators:
        return None
    ind_id = str(unit.get("indicator_id") or "").strip()
    if ind_id:
        for ind in indicators:
            if str(ind.get("id") or "") == ind_id:
                return ind
    title = str(unit.get("title") or "").strip()
    if not title:
        return None
    matches = [
        ind for ind in indicators
        if str(ind.get("name") or "").strip() and str(ind.get("name") or "").strip() in title
    ]
    if not matches:
        return None
    matches.sort(key=lambda x: len(str(x.get("name") or "").strip()), reverse=True)
    return matches[0]


def collect_project_ppt_materials(
    conn: Any,
    project_id: str,
    *,
    unit_ids: list[str] | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    blobs_root: Path | str | None = None,
) -> dict[str, Any]:
    proj = _repo.get_project(conn, project_id)
    if proj is None:
        raise FileNotFoundError(f"项目不存在：{project_id}")

    all_units = _repo.list_units(conn, project_id)
    group_parents_with_children = {
        str(u.get("parent_unit_id") or "")
        for u in all_units
        if u.get("unit_kind") == "group_session" and u.get("parent_unit_id")
    }
    indicators = _repo.list_indicators(conn, project_id)
    budget_lines = _repo.list_budget_lines(conn, project_id)
    allowed_ids = {str(x).strip() for x in (unit_ids or []) if str(x).strip()}
    ds = str(date_start or "").strip()
    de = str(date_end or "").strip()

    included: list[dict[str, Any]] = []
    pending_units: list[dict[str, Any]] = []
    skipped_count = 0

    total_actual = 0
    total_volunteers = 0
    total_expense = 0.0
    sat_scores: list[float] = []

    from engine.v7 import pack_generator as _pack

    for u in all_units:
        uid = str(u["id"])
        # 保密个案严禁进入汇报 PPT；有子节次的小组父容器不重复计为单独一场活动
        if u.get("unit_kind") == "case":
            continue
        if u.get("unit_kind") == "group" and uid in group_parents_with_children:
            continue
        if allowed_ids and uid not in allowed_ids:
            continue
        facts = _repo.ensure_unit_facts(conn, uid)
        occ = str(facts.get("occurred_date") or "").strip()[:10]

        if ds and (not occ or occ < ds):
            skipped_count += 1
            continue
        if de and (not occ or occ > de):
            skipped_count += 1
            continue

        notes = _repo.list_unit_notes(conn, uid)
        expenses = _repo.list_unit_expenses(conn, uid)
        deliverables = _repo.list_deliverables(conn, project_id, unit_id=uid)
        photos, _mat_photos = _pack.select_unit_photos_for_doc(
            conn, uid, doc_key="brief", max_activity=4, max_material=0
        )

        if not _is_unit_conducted(facts, notes, photos, expenses, deliverables, u):
            skipped_count += 1
            pending_units.append({
                "id": uid,
                "seq_no": int(u.get("seq_no") or 0),
                "title": str(u.get("title") or ""),
                "occurred_date": occ,
                "location": _clean_location(facts.get("location") or ""),
            })
            continue

        unit_title = str(u.get("title") or "")
        act_cnt = int(facts.get("actual_count") or 0)
        vol_cnt = int(facts.get("volunteer_count") or 0)
        exp_sum = round(sum(float(e.get("amount") or 0.0) for e in expenses), 2)
        sat = facts.get("satisfaction_score")
        total_actual += act_cnt
        total_volunteers += vol_cnt
        total_expense += exp_sum
        if sat is not None:
            try:
                sat_scores.append(float(sat))
            except (TypeError, ValueError):
                pass

        brief_excerpt, brief_image_blobs, brief_photo_refs = _extract_brief_from_deliverables(
            conn, deliverables, blobs_root, title=unit_title
        )
        merged_photos = sorted(list(photos[:4]), key=_photo_rank)
        if len(merged_photos) < 2 and brief_photo_refs:
            merged_photos.extend(brief_photo_refs[: 4 - len(merged_photos)])
        merged_photos = sorted(merged_photos, key=_photo_rank)

        clean_highlights = _clean_text_list(
            [str(x) for x in (facts.get("highlights") or [])],
            title=unit_title,
        )
        clean_notes = _clean_text_list(
            [str(n.get("content") or "") for n in notes],
            title=unit_title,
        )

        included.append({
            "id": uid,
            "seq_no": u.get("seq_no") or 0,
            "indicator_id": u.get("indicator_id"),
            "title": unit_title,
            "occurred_date": occ,
            "location": _clean_location(facts.get("location") or ""),
            "target_audience": str(facts.get("target_audience") or "").strip(),
            "actual_count": act_cnt,
            "volunteer_count": vol_cnt,
            "satisfaction_score": float(sat) if sat is not None else None,
            "expense_total": exp_sum,
            "highlights": clean_highlights,
            "notes": clean_notes,
            "photos": merged_photos[:4],
            "brief_excerpt": brief_excerpt,
            "brief_photo_refs": brief_photo_refs,
            "brief_image_blobs": brief_image_blobs,
            "brief_images": brief_image_blobs,
        })

    pending_units.sort(
        key=lambda x: (
            str(x.get("occurred_date") or "").strip() or "9999-99-99",
            int(x.get("seq_no") or 0),
            str(x.get("title") or ""),
        )
    )

    included_ids = {str(u["id"]) for u in included}
    ind_done: dict[str, int] = {str(ind.get("id") or ""): 0 for ind in indicators}
    ind_total: dict[str, int] = {str(ind.get("id") or ""): 0 for ind in indicators}
    for u in all_units:
        matched = _match_unit_indicator(u, indicators)
        if matched is None:
            continue
        mid = str(matched.get("id") or "")
        ind_total[mid] = ind_total.get(mid, 0) + 1
        if str(u.get("id")) in included_ids:
            ind_done[mid] = ind_done.get(mid, 0) + 1

    indicator_progress: list[dict[str, Any]] = []
    for ind in indicators:
        iid = str(ind.get("id") or "")
        done_cnt = int(ind_done.get(iid, 0))
        target_cnt = int(ind.get("target_units") or 0) or int(ind_total.get(iid, 0)) or 1
        indicator_progress.append({
            "id": iid,
            "name": str(ind.get("name") or "指标").strip(),
            "done": done_cnt,
            "target": target_cnt,
            "pct": round(done_cnt / target_cnt * 100.0, 1) if target_cnt > 0 else 0.0,
            "target_people": int(ind.get("target_people") or 0),
            "planned_budget": round(float(ind.get("planned_budget") or 0.0), 2),
        })

    hero_photo: dict[str, Any] | None = None
    photo_units = [u for u in included if u.get("photos")]
    if photo_units:
        preferred = next(
            (u for u in photo_units if any(k in str(u.get("title") or "") for k in _HERO_TITLE_KEYWORDS)),
            photo_units[0],
        )
        first_photo = dict(preferred["photos"][0])
        first_photo["caption"] = f"{preferred.get('title') or ''} · 现场实景"
        hero_photo = first_photo

    avg_sat = round(sum(sat_scores) / len(sat_scores), 2) if sat_scores else None

    budget_sum = round(sum(float(b.get("planned_amount") or 0.0) for b in budget_lines), 2)
    proj_budget = float(proj.get("total_budget") or 0.0)
    total_budget = round(budget_sum if budget_sum > 0 else proj_budget, 2)
    budget_exec_pct = (
        round(total_expense / total_budget * 100.0, 1) if total_budget > 0 else None
    )

    total_units = len(all_units)
    completion_pct = round(len(included) / total_units * 100.0, 1) if total_units > 0 else 0.0

    evidence_sources: list[str] = [
        f"已开展活动硬校验台账（纳入 {len(included)} 场 / 项目活动共 {total_units} 场）",
        f"现场实到与志愿者签到汇总（服务 {total_actual} 人次 / 志愿者 {total_volunteers} 人次）",
    ]
    if avg_sat is not None:
        evidence_sources.append(f"服务对象满意度测评记录（平均 {avg_sat} 分）")
    if total_expense > 0:
        evidence_sources.append(f"活动决算与报销明细汇总（¥{round(total_expense, 2):.2f}）")
    if indicators:
        evidence_sources.append(f"项目指标表（{len(indicators)} 项）")
    if budget_lines:
        evidence_sources.append(
            f"项目预算行汇总（{len(budget_lines)} 条，合计 ¥{total_budget:.2f}）"
        )

    return {
        "project": proj,
        "date_start": ds,
        "date_end": de,
        "indicators": indicators,
        "indicator_progress": indicator_progress,
        "hero_photo": hero_photo,
        "budget_lines": budget_lines,
        "included": included,
        "pending_units": pending_units,
        "included_count": len(included),
        "skipped_count": skipped_count,
        "stats": {
            "activity_count": len(included),
            "total_actual": total_actual,
            "total_volunteers": total_volunteers,
            "total_expense": round(total_expense, 2),
            "avg_satisfaction": avg_sat,
            "total_units": total_units,
            "completion_pct": completion_pct,
            "total_budget": total_budget,
            "budget_exec_pct": budget_exec_pct,
            "evidence_sources": evidence_sources,
        },
    }
