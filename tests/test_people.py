"""人员通讯录引擎测试。

需要一个真实 PostgreSQL（引擎大量使用 PG 数组 / ANY / jsonb）：
    SW_TEST_PG_DSN="host=127.0.0.1 port=54329 user=sw dbname=swtest" pytest tests/test_people.py
没设置该变量时整个文件跳过，不影响其他测试。
"""
from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

DSN = os.environ.get("SW_TEST_PG_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="需要 SW_TEST_PG_DSN 指向一个可随意清空的测试库")

if DSN:
    import psycopg
    from engine import people as P
    from engine.people import Actor, PeopleError

BASE_SCHEMA = """
DROP SCHEMA public CASCADE; CREATE SCHEMA public;
CREATE TABLE users(id serial PRIMARY KEY, username text UNIQUE NOT NULL, real_name text DEFAULT '',
  role text NOT NULL, enabled boolean DEFAULT true);
CREATE TABLE audit_log(id bigserial PRIMARY KEY, user_id int, action text NOT NULL, project text,
  target text, detail jsonb, ip text, ts timestamptz DEFAULT now());
INSERT INTO users(username, real_name, role) VALUES
  ('admin','管理员','admin'),('ed','小李','editor'),('ed2','小王','editor'),('vw','小张','viewer');
"""


@pytest.fixture()
def conn():
    from api.db import run_migrations
    c = psycopg.connect(DSN)
    with c.cursor() as cur:
        cur.execute(BASE_SCHEMA)
    c.commit()
    run_migrations(DSN)
    yield c
    c.close()


def actor(uid=2, role="editor", read=(), write=()):
    return Actor(user_id=uid, role=role, read_projects=set(read), write_projects=set(write))


ADMIN = lambda: actor(1, "admin")                      # noqa: E731
ED_A = lambda: actor(2, "editor", ["A"], ["A"])        # noqa: E731
ED_B = lambda: actor(3, "editor", ["B"], ["B"])        # noqa: E731
VIEWER_A = lambda: actor(4, "viewer", ["A"], [])       # noqa: E731


def mk(conn, a, name="王建国", **kw):
    data = {"name": name, "category": "resident", "phone": "13812345678",
            "address_building": "3栋502", "projects": ["A"], **kw}
    return P.create_person(conn, a, data, force=True)


# ------------------------------------------------------------------ 脱敏 / 工具
def test_mask_and_digits():
    assert P.mask_phone("138-1234-5678") == "138****5678"
    assert P.mask_phone("") == ""
    assert P.mask_phone("12345") == "***45"


def test_category_alias():
    assert P.normalize_category("居民") == "resident"
    assert P.normalize_category("合作单位") == "partner"
    assert P.normalize_category("网格员") == "grid_member"
    assert P.normalize_category("微网格员") == "grid_member"
    assert P.normalize_category("grid_member") == "grid_member"
    assert P.normalize_category("") == "resident"
    with pytest.raises(PeopleError) as exc:
        P.normalize_category("外星人")
    assert "网格员" in exc.value.message


def test_create_grid_member_via_alias(conn):
    p = P.create_person(conn, ED_A(), {"name": "陈示例", "category": "微网格员", "projects": ["A"]}, force=True)
    assert p["category"] == "grid_member"
    assert p["category_label"] == "网格员"
    st = P.stats(conn, ED_A())
    assert st["by_category"]["grid_member"] == 1


# ------------------------------------------------------------------ 增删改查
def test_create_and_detail_masks_phone(conn):
    p = mk(conn, ED_A())
    assert p["phone_masked"] == "138****5678"
    assert "phone" not in p and "sensitive" not in p
    assert p["projects"] == ["A"]
    assert p["can_write"] is True


def test_viewer_sees_only_l1(conn):
    p = mk(conn, ED_A(), traits="戴眼镜", address_detail="3栋502室")
    v = P.person_detail(conn, VIEWER_A(), p["id"])
    assert v["name"] == "王建国" and v["address_building"] == "3栋502"
    for k in ("traits", "address_detail", "next_follow_at", "phone2_masked"):
        assert k not in v
    assert v["notes"] == [] and v["can_write"] is False
    with pytest.raises(PeopleError) as e:
        P.list_notes(conn, VIEWER_A(), p["id"])
    assert e.value.status == 403
    with pytest.raises(PeopleError):
        P.reveal_phone(conn, VIEWER_A(), p["id"])


def test_viewer_cannot_write(conn):
    p = mk(conn, ED_A())
    v = VIEWER_A()
    with pytest.raises(PeopleError) as e:
        P.update_person(conn, v, p["id"], {"name": "改名"})
    assert e.value.status == 403
    with pytest.raises(PeopleError):
        P.add_note(conn, v, p["id"], "x")
    with pytest.raises(PeopleError):
        P.create_person(conn, v, {"name": "新人", "projects": ["A"]})


def test_project_scope_isolation(conn):
    pa = mk(conn, ED_A(), name="甲")
    mk(conn, ED_B(), name="乙", projects=["B"])
    names = lambda a: {i["name"] for i in P.list_people(conn, a)["items"]}   # noqa: E731
    assert names(ED_A()) == {"甲"}
    assert names(ED_B()) == {"乙"}
    assert names(ADMIN()) == {"甲", "乙"}
    # 越权读：404，不泄露存在性
    with pytest.raises(PeopleError) as e:
        P.person_detail(conn, ED_B(), pa["id"])
    assert e.value.status == 404
    with pytest.raises(PeopleError):
        P.update_person(conn, ED_B(), pa["id"], {"name": "x"})


def test_public_library_visible_to_all_writable_by_editors(conn):
    pub = P.create_person(conn, ED_A(), {"name": "区民政科", "category": "partner"}, force=True)
    assert pub["projects"] == []
    assert P.person_detail(conn, ED_B(), pub["id"])["name"] == "区民政科"
    P.update_person(conn, ED_B(), pub["id"], {"org": "民政"})
    assert P.person_detail(conn, VIEWER_A(), pub["id"])["can_write"] is False


def test_readonly_project_blocks_write(conn):
    p = mk(conn, ED_A())
    ro = actor(5, "editor", read=["A"], write=[])
    assert P.person_detail(conn, ro, p["id"])["name"] == "王建国"
    with pytest.raises(PeopleError) as e:
        P.update_person(conn, ro, p["id"], {"org": "x"})
    assert e.value.code == "READONLY"
    with pytest.raises(PeopleError):
        P.create_person(conn, ro, {"name": "新", "projects": ["A"]})


def test_cannot_move_person_into_unwritable_project(conn):
    p = mk(conn, ED_A())
    with pytest.raises(PeopleError):
        P.update_person(conn, ED_A(), p["id"], {"projects": ["A", "B"]})
    out = P.update_person(conn, ADMIN(), p["id"], {"projects": ["A", "B"]})
    assert out["projects"] == ["A", "B"]


def test_update_phone_refreshes_tail4(conn):
    p = mk(conn, ED_A())
    P.update_person(conn, ED_A(), p["id"], {"phone": "139 0000 9999"})
    r = P.list_people(conn, ED_A(), q="9999")
    assert [i["id"] for i in r["items"]] == [p["id"]]
    assert P.reveal_phone(conn, ED_A(), p["id"])["phone"] == "13900009999"


def test_validation(conn):
    with pytest.raises(PeopleError):
        P.create_person(conn, ED_A(), {"name": "  ", "projects": ["A"]})
    with pytest.raises(PeopleError):
        P.create_person(conn, ED_A(), {"name": "x", "phone": "12", "projects": ["A"]})
    with pytest.raises(PeopleError):
        P.create_person(conn, ED_A(), {"name": "x", "next_follow_at": "明天", "projects": ["A"]})
    p = P.create_person(conn, ED_A(), {"name": "x", "tags": "独居, 高龄、独居", "projects": ["A"]})
    assert p["tags"] == ["独居", "高龄"]


def test_sensitive_slot_never_exposed(conn):
    p = mk(conn, ED_A())
    with conn.cursor() as cur:
        cur.execute("UPDATE people SET sensitive = '{\"id_last4\":\"7777\"}' WHERE id=%s", (p["id"],))
    conn.commit()
    d = P.person_detail(conn, ED_A(), p["id"])
    assert "7777" not in str(d)
    P.update_person(conn, ED_A(), p["id"], {"sensitive": {"x": 1}, "name": "王建国"})
    csv_text = P.export_csv(conn, ADMIN())
    assert "7777" not in csv_text


# ------------------------------------------------------------------ 重复 / 合并
def test_duplicate_detection(conn):
    mk(conn, ED_A())
    with pytest.raises(PeopleError) as e:
        P.create_person(conn, ED_A(), {"name": "王建国", "phone": "138-1234-5678",
                                       "projects": ["A"]})
    assert e.value.status == 409 and e.value.code == "DUPLICATE"
    assert len(e.value.extra["duplicates"]) == 1
    # 同名不同电话不同楼栋 → 不算重复
    P.create_person(conn, ED_A(), {"name": "王建国", "phone": "13999990000",
                                   "address_building": "9栋101", "projects": ["A"]})
    # 看不见的范围不参与重复检测
    P.create_person(conn, ED_B(), {"name": "王建国", "phone": "13812345678", "projects": ["B"]})


def test_merge(conn):
    a = mk(conn, ED_A(), name="王建国", phone="", tags=["独居"])
    b = mk(conn, ED_A(), name="老王", phone="13800001111", tags=["高龄"])
    P.add_note(conn, ED_A(), b["id"], "上门送药", noted_at="2026-12-01")
    P.link_activity(conn, ED_A(), b["id"], "A", "01-义诊")
    out = P.merge_people(conn, ED_A(), a["id"], [b["id"]])
    assert set(out["tags"]) == {"独居", "高龄"}
    assert out["has_phone"] is True
    assert len(out["notes"]) == 1 and out["last_contact_at"] == "2026-12-01"
    assert out["activities"][0]["activity_dir"] == "01-义诊"
    old = P.get_person_row(conn, ED_A(), b["id"])[0]
    assert old["status"] == "merged" and old["merged_into"] == a["id"]
    # 已合并源记录不能因清空 person_projects 落入公共库导致跨项目泄露
    with pytest.raises(PeopleError) as exc_info:
        P.get_person_row(conn, ED_B(), b["id"])
    assert exc_info.value.status == 404
    with pytest.raises(PeopleError) as exc_info:
        P.reveal_phone(conn, ED_B(), b["id"])
    assert exc_info.value.status == 404
    assert P.list_people(conn, ED_A())["total"] == 1
    with pytest.raises(PeopleError):
        P.update_person(conn, ED_A(), b["id"], {"name": "x"})
    with pytest.raises(PeopleError):
        P.merge_people(conn, ED_A(), a["id"], [a["id"]])


# ------------------------------------------------------------------ 状态 / 删除
def test_archive_hides_but_keeps(conn):
    p = mk(conn, ED_A())
    P.set_status(conn, ED_A(), p["id"], "moved", "搬去外地")
    assert P.list_people(conn, ED_A())["total"] == 0
    r = P.list_people(conn, ED_A(), status="moved")
    assert r["items"][0]["status_reason"] == "搬去外地"
    assert P.list_people(conn, ED_A(), status="all")["total"] == 1
    P.set_status(conn, ED_A(), p["id"], "active")
    assert P.list_people(conn, ED_A())["total"] == 1
    with pytest.raises(PeopleError):
        P.set_status(conn, ED_A(), p["id"], "merged")


def test_hard_delete_admin_only_and_cascades(conn):
    p = mk(conn, ED_A())
    P.add_note(conn, ED_A(), p["id"], "x")
    with pytest.raises(PeopleError):
        P.delete_person(conn, ED_A(), p["id"])
    P.delete_person(conn, ADMIN(), p["id"])
    with conn.cursor() as cur:
        cur.execute("SELECT (SELECT count(*) FROM people),(SELECT count(*) FROM person_notes),"
                    "(SELECT count(*) FROM person_projects)")
        assert cur.fetchone() == (0, 0, 0)


# ------------------------------------------------------------------ 互动记录
def test_notes_update_last_contact_and_follow(conn):
    p = mk(conn, ED_A())
    P.add_note(conn, ED_A(), p["id"], "电话问候", noted_at="2026-12-10", next_follow_at="2026-12-30")
    P.add_note(conn, ED_A(), p["id"], "补记旧事", noted_at="2026-11-01")
    d = P.person_detail(conn, ED_A(), p["id"])
    assert d["last_contact_at"] == "2026-12-10"       # 补记旧日期不会把最后联系往回拨
    assert d["next_follow_at"] == "2026-12-30"
    assert [n["content"] for n in d["notes"]] == ["电话问候", "补记旧事"]
    with pytest.raises(PeopleError):
        P.add_note(conn, ED_A(), p["id"], "  ")


def test_note_edit_only_author_or_admin(conn):
    p = P.create_person(conn, ED_A(), {"name": "共享", "projects": ["A"]})
    ed2 = actor(3, "editor", ["A"], ["A"])
    nid = P.add_note(conn, ED_A(), p["id"], "我写的")["id"]
    with pytest.raises(PeopleError) as e:
        P.update_note(conn, ed2, p["id"], nid, "被改")
    assert e.value.status == 403
    P.update_note(conn, ED_A(), p["id"], nid, "自己改")
    P.update_note(conn, ADMIN(), p["id"], nid, "管理员改")
    notes = P.list_notes(conn, ed2, p["id"])
    assert notes[0]["content"] == "管理员改" and notes[0]["can_edit"] is False


# ------------------------------------------------------------------ 搜索 / 预警
def test_search_variants(conn):
    a = mk(conn, ED_A(), name="张秀英", tags=["独居老人"], org="")
    mk(conn, ED_A(), name="李明", phone="13700006666", address_building="5栋201")
    s = lambda q, act=None: [i["name"] for i in P.list_people(conn, act or ED_A(), q=q)["items"]]  # noqa: E731
    assert s("秀") == ["张秀英"]
    assert s("独居") == ["张秀英"]
    assert s("5栋") == ["李明"]
    assert s("6666") == ["李明"]
    assert s("137000") == ["李明"]                       # editor 可按部分号码查
    assert s("137000", VIEWER_A()) == []                 # viewer 不行
    assert s("6666", VIEWER_A()) == ["李明"]             # 但可以按尾号
    assert s("%") == [] and s("_") == []                 # LIKE 通配符被转义
    assert a["id"]


def test_overdue_and_follow_due_filters(conn):
    today = date(2026, 12, 23)
    old = mk(conn, ED_A(), name="久未联系", last_contact_at="2026-10-01")
    mk(conn, ED_A(), name="刚联系", last_contact_at="2026-12-20")
    never = mk(conn, ED_A(), name="从未联系")
    due = mk(conn, ED_A(), name="到期", last_contact_at="2026-12-20", next_follow_at="2026-12-22")
    mk(conn, ED_A(), name="未到期", last_contact_at="2026-12-20", next_follow_at="2027-01-05")
    r = P.list_people(conn, ED_A(), overdue_days=30, today=today)
    assert {i["name"] for i in r["items"]} == {"久未联系", "从未联系"}
    r = P.list_people(conn, ED_A(), follow_due=True, today=today)
    assert [i["name"] for i in r["items"]] == ["到期"]
    with pytest.raises(PeopleError):
        P.list_people(conn, VIEWER_A(), follow_due=True)
    st = P.stats(conn, ED_A(), today=today)
    assert st["active_total"] == 5 and st["overdue"] == 2 and st["follow_due"] == 1
    assert "overdue" not in P.stats(conn, VIEWER_A(), today=today)
    assert old["id"] and never["id"] and due["id"]
    assert P.due_summary(conn, today=today) == {"follow_due": 1, "overdue": 2, "overdue_days": 30}


def test_mine_filter_and_owner_validation(conn):
    p = mk(conn, ED_A())
    with pytest.raises(PeopleError):
        P.update_person(conn, ED_A(), p["id"], {"follow_owner_id": 9999})
    P.update_person(conn, ED_A(), p["id"], {"follow_owner_id": 2})
    assert P.list_people(conn, ED_A(), mine=True)["total"] == 1
    assert P.list_people(conn, actor(3, "editor", ["A"], ["A"]), mine=True)["total"] == 0


# ------------------------------------------------------------------ 活动联动
def test_activity_link(conn):
    p = mk(conn, ED_A())
    P.link_activity(conn, ED_A(), p["id"], "A", "02-茶话会", "organizer")
    P.link_activity(conn, ED_A(), p["id"], "A", "02-茶话会", "participant")   # 幂等
    items = P.people_of_activity(conn, VIEWER_A(), "A", "02-茶话会")
    assert len(items) == 1 and items[0]["activity_role"] == "participant"
    assert items[0]["phone_masked"] == "138****5678"
    with pytest.raises(PeopleError):
        P.people_of_activity(conn, ED_B(), "A", "02-茶话会")
    P.unlink_activity(conn, ED_A(), p["id"], "A", "02-茶话会")
    assert P.people_of_activity(conn, ED_A(), "A", "02-茶话会") == []
    with pytest.raises(PeopleError):
        P.link_activity(conn, ED_A(), p["id"], "A", "x", "boss")


# ------------------------------------------------------------------ 导入导出
CSV_SAMPLE = ("姓名,类别,手机,楼栋,标签,备注\n"
              "赵阿姨,居民,13811112222,1栋101,独居老人,爱养花\n"
              "钱主任,工作人员,13633334444,,,街道办\n"
              ",居民,13500000000,,,缺姓名\n"
              "外星人,火星人,,,,\n").encode("utf-8")


def test_import_preview_then_commit(conn):
    rows = P.parse_table("x.csv", CSV_SAMPLE)
    assert len(rows) == 4
    rep = P.import_people(conn, ED_A(), rows, default_projects=["A"], dry_run=True)
    assert rep["created"] == 2 and len(rep["errors"]) == 2
    assert {e["row"] for e in rep["errors"]} == {4, 5}
    assert P.list_people(conn, ED_A())["total"] == 0          # 预览不落库
    P.import_people(conn, ED_A(), rows, default_projects=["A"], dry_run=False)
    assert P.list_people(conn, ED_A())["total"] == 2
    rep2 = P.import_people(conn, ED_A(), rows, default_projects=["A"], dry_run=False)
    assert rep2["skipped"] == 2 and rep2["created"] == 0       # 重复导入被跳过
    assert P.list_people(conn, ED_A())["total"] == 2


def test_import_respects_project_permission(conn):
    rows = P.parse_table("x.csv", b"name,projects\nA,B\n")
    rep = P.import_people(conn, ED_A(), rows, dry_run=False)
    assert rep["created"] == 0 and len(rep["errors"]) == 1
    rows2 = P.parse_table("x.csv", b"name,projects\nA,\"A,B\"\n")
    assert P.import_people(conn, ED_A(), rows2, dry_run=False)["errors"][0]["message"].endswith("没有写权限")


def test_import_header_required():
    with pytest.raises(PeopleError):
        P.parse_table("x.csv", b"phone\n123\n")
    with pytest.raises(PeopleError):
        P.parse_table("x.csv", "姓名\n".encode())


def test_export_admin_only_and_formula_safe(conn):
    mk(conn, ED_A(), name="=cmd|' /C calc'!A0")
    with pytest.raises(PeopleError):
        P.export_csv(conn, ED_A())
    out = P.export_csv(conn, ADMIN())
    assert "'=cmd" in out and "13812345678" in out


def test_pagination_cap(conn):
    for i in range(3):
        mk(conn, ED_A(), name=f"人{i}", phone="", address_building=f"{i}栋")
    r = P.list_people(conn, ED_A(), limit=2, offset=1)
    assert r["total"] == 3 and len(r["items"]) == 2
    assert P.list_people(conn, ED_A(), limit=9999)["limit"] == P.MAX_PAGE
