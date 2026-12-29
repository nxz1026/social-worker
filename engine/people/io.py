"""人员通讯录 CSV / Excel 导入与导出。"""
from __future__ import annotations

import csv
import io
import itertools
import re
from typing import Any

from .common import (
    CATEGORY_LABELS,
    MAX_IMPORT_ROWS,
    STATUS_LABELS,
    Actor,
    PeopleError,
    _SELECT,
    _build_fields,
    _cur,
    _iso,
    _normalize_projects,
    _require_write,
    _scope_sql,
    _tx,
    mask_phone,
)
from .crud import _insert

_HEADER_MAP = {
    "姓名": "name", "名字": "name", "name": "name",
    "类别": "category", "类型": "category", "category": "category",
    "电话": "phone", "手机": "phone", "手机号": "phone", "联系电话": "phone", "phone": "phone",
    "备用电话": "phone2", "电话2": "phone2", "phone2": "phone2",
    "楼栋": "address_building", "楼栋门牌": "address_building", "住址": "address_building",
    "地址": "address_building", "address_building": "address_building",
    "详细住址": "address_detail", "address_detail": "address_detail",
    "单位": "org", "所属单位": "org", "org": "org",
    "岗位": "position", "职务": "position", "position": "position",
    "标签": "tags", "tags": "tags",
    "特征": "traits", "特征备注": "traits", "备注": "traits", "traits": "traits",
    "项目": "projects", "所属项目": "projects", "projects": "projects",
    "下次跟进": "next_follow_at", "next_follow_at": "next_follow_at",
    "最后联系": "last_contact_at", "last_contact_at": "last_contact_at",
}


def parse_table(filename: str, content: bytes) -> list[dict]:
    """把上传的 CSV / xlsx 解析成 [{字段: 值}]；表头支持中英文。"""
    name = (filename or "").lower()
    rows: list[list[Any]]
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        wb = None
        try:
            wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
            if not wb.worksheets:
                raise PeopleError(400, "VALIDATION", "xlsx 文件里没有工作表")
            ws = wb.worksheets[0]
            rows = [list(r) for r in itertools.islice(ws.iter_rows(values_only=True),
                                                      MAX_IMPORT_ROWS + 50)]
        except PeopleError:
            raise
        except Exception:
            raise PeopleError(400, "VALIDATION", "xlsx 文件损坏或无法解析") from None
        finally:
            if wb is not None:
                try:
                    wb.close()
                except Exception:
                    pass
    else:
        text = None
        for enc in ("utf-8-sig", "gb18030"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise PeopleError(400, "VALIDATION", "无法识别文件编码，请另存为 UTF-8 的 CSV 或 xlsx")
        rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(str(c or "").strip() for c in r)]
    if len(rows) < 2:
        raise PeopleError(400, "VALIDATION", "文件里没有数据行（第一行应为表头）")
    if len(rows) - 1 > MAX_IMPORT_ROWS:
        raise PeopleError(400, "VALIDATION", f"一次最多导入 {MAX_IMPORT_ROWS} 行")
    header = [_HEADER_MAP.get(str(h or "").strip().lower(), _HEADER_MAP.get(str(h or "").strip()))
              for h in rows[0]]
    if "name" not in header:
        raise PeopleError(400, "VALIDATION", "表头里必须有「姓名」列")
    out = []
    for r in rows[1:]:
        item = {}
        for key, val in zip(header, r):
            if key and val not in (None, ""):
                item[key] = val.strip() if isinstance(val, str) else val
        out.append(item)
    return out


def import_people(conn, actor: Actor, rows: list[dict], *, default_projects: list[str] | None = None,
                  dry_run: bool = True, on_duplicate: str = "skip") -> dict:
    """批量导入：先 dry_run 预览，再确认写入。整批同一事务。"""
    if not actor.can_edit_role:
        raise PeopleError(403, "FORBIDDEN", "当前账号只有查看权限，不能导入")
    if on_duplicate not in ("skip", "create"):
        raise PeopleError(400, "VALIDATION", "on_duplicate 只能是 skip 或 create")
    if len(rows) > MAX_IMPORT_ROWS:
        raise PeopleError(400, "VALIDATION", f"一次最多导入 {MAX_IMPORT_ROWS} 行")
    default_projects = _normalize_projects(default_projects)
    report: dict[str, Any] = {"total": len(rows), "created": 0, "skipped": 0, "errors": [],
                              "duplicates": [], "dry_run": dry_run}
    parsed: list[tuple[int, dict, list[str]]] = []
    for idx, raw in enumerate(rows, start=2):  # 行号按表格（表头是第 1 行）
        try:
            projects = _normalize_projects(raw.get("projects")
                                           if isinstance(raw.get("projects"), list)
                                           else re.split(r"[,，、;；]", str(raw.get("projects") or ""))
                                           ) or default_projects
            _require_write(actor, projects)
            if not actor.is_admin:
                for p in projects:
                    if p not in actor.write_projects:
                        raise PeopleError(403, "READONLY", f"项目 {p} 你没有写权限")
            fields = _build_fields({k: v for k, v in raw.items() if k != "projects"}, partial=False)
            parsed.append((idx, fields, projects))
        except PeopleError as e:
            report["errors"].append({"row": idx, "name": str(raw.get("name") or ""),
                                     "message": e.message})
    existing_by_name: dict[str, list[dict]] = {}
    names = sorted({f["name"] for _i, f, _p in parsed})
    if names:
        scope, sp = _scope_sql(actor)
        with _cur(conn) as cur:
            cur.execute(
                f"SELECT p.name, p.phone, p.address_building FROM people p "
                f"WHERE p.status = 'active' AND p.name = ANY(%s) AND {scope}",
                [names] + sp)
            for r in cur.fetchall():
                existing_by_name.setdefault(r["name"], []).append(r)

    def _is_duplicate(name: str, phone: str, building: str) -> bool:
        for r in existing_by_name.get(name, []):
            if phone and r["phone"] == phone:
                return True
            if building and r["address_building"] == building:
                return True
            if not phone and not building:
                return True
        return False

    prepared: list[tuple[int, dict, list[str]]] = []
    seen_np: set[tuple] = set()
    seen_nb: set[tuple] = set()
    seen_name: set[str] = set()
    for idx, fields, projects in parsed:
        name = fields["name"]
        phone = fields.get("phone", "")
        building = fields.get("address_building", "")
        dup = _is_duplicate(name, phone, building)
        if phone and (name, phone) in seen_np:
            dup = True
        if building and (name, building) in seen_nb:
            dup = True
        if not phone and not building and name in seen_name:
            dup = True
        if phone:
            seen_np.add((name, phone))
        if building:
            seen_nb.add((name, building))
        if not phone and not building:
            seen_name.add(name)
        if dup and on_duplicate == "skip":
            report["skipped"] += 1
            report["duplicates"].append({"row": idx, "name": name})
            continue
        prepared.append((idx, fields, projects))
    report["created"] = len(prepared)
    if dry_run or not prepared:
        report["preview"] = [{"row": i, "name": f["name"], "category": f.get("category", "resident"),
                              "phone_masked": mask_phone(f.get("phone", "")),
                              "building": f.get("address_building", ""), "projects": p}
                             for i, f, p in prepared[:50]]
        return report
    with _tx(conn):
        with _cur(conn) as cur:
            for _i, fields, projects in prepared:
                _insert(cur, actor, fields, projects)
    return report


EXPORT_COLUMNS = [
    ("姓名", "name"), ("类别", "category_label"), ("电话", "phone"), ("备用电话", "phone2"),
    ("楼栋", "address_building"), ("详细住址", "address_detail"), ("单位", "org"),
    ("岗位", "position"), ("标签", "tags"), ("特征备注", "traits"), ("状态", "status_label"),
    ("最后联系", "last_contact_at"), ("下次跟进", "next_follow_at"), ("项目", "projects"),
]


def export_csv(conn, actor: Actor, *, status: str = "active") -> str:
    """导出完整数据。仅 admin；sensitive 预留字段永不导出。"""
    if not actor.is_admin:
        raise PeopleError(403, "FORBIDDEN", "仅管理员可导出")
    where, params = "p.status <> 'merged'", []
    if status != "all":
        where, params = "p.status = %s", [status]
    with _cur(conn) as cur:
        cur.execute(f"{_SELECT} WHERE {where} ORDER BY p.name, p.id", params)
        rows = cur.fetchall()
        cur.execute("SELECT person_id, project FROM person_projects")
        pmap: dict[int, list[str]] = {}
        for r in cur.fetchall():
            pmap.setdefault(r["person_id"], []).append(r["project"])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c[0] for c in EXPORT_COLUMNS])
    for r in rows:
        rec = dict(r)
        rec["category_label"] = CATEGORY_LABELS.get(r["category"], r["category"])
        rec["status_label"] = STATUS_LABELS.get(r["status"], r["status"])
        rec["tags"] = "、".join(r["tags"] or [])
        rec["projects"] = "、".join(pmap.get(r["id"], []))
        w.writerow([_csv_safe(_iso(rec.get(k)) if rec.get(k) is not None else "")
                    for _, k in EXPORT_COLUMNS])
    return buf.getvalue()


def _csv_safe(v: Any) -> str:
    """防 CSV 公式注入：以 = + - @ / 制表符 / 回车开头（或前导空白后跟公式字符）的文本前补单引号。"""
    s = str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r") or s.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s
