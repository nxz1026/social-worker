from __future__ import annotations

import asyncio
import io
import os
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import HTTPException

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api.routes import activities as act_route  # noqa: E402
from engine import projects as _projects  # noqa: E402

ADMIN = {"id": 1, "username": "admin", "role": "admin", "projects": {}}
NO_ACCESS = {"id": 2, "username": "u2", "role": "viewer", "projects": {}}


@pytest.fixture()
def export_env(tmp_path: Path, monkeypatch):
    proj_dir = tmp_path / "proj1"
    act_dir = proj_dir / "活动" / "01-破冰活动-社区"
    (act_dir / "照片").mkdir(parents=True, exist_ok=True)
    (act_dir / ".trash").mkdir(parents=True, exist_ok=True)
    (proj_dir / "project.yaml").write_text("name: proj1\n", encoding="utf-8")
    (act_dir / "activity.yaml").write_text("code: A01\n", encoding="utf-8")
    (act_dir / "照片" / "p1.jpg").write_bytes(b"jpgdata")
    (act_dir / ".trash" / "deleted.txt").write_text("trash", encoding="utf-8")
    (act_dir / "~.docx").write_text("temp", encoding="utf-8")
    (act_dir / "a.tmp").write_text("tmp", encoding="utf-8")
    (act_dir / ".DS_Store").write_text("ds", encoding="utf-8")

    monkeypatch.setattr(_projects, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(
        act_route,
        "project_meta_or_404",
        lambda name: {"name": name, "short": name, "dir": proj_dir},
    )
    return proj_dir


async def _collect_body(resp) -> bytes:
    chunks = []
    async for chunk in resp.body_iterator:
        chunks.append(chunk)
    return b"".join(chunks)


def test_export_activity_zip_contents(export_env: Path):
    resp = act_route.api_export_activity("proj1", "01-破冰活动-社区", user=ADMIN)
    date_str = datetime.now().strftime("%Y%m%d")
    cd = resp.headers.get("content-disposition", "")
    assert f"{date_str}.zip" in cd
    raw = asyncio.run(_collect_body(resp))
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        names = set(zf.namelist())
    assert names == {"activity.yaml", "照片/p1.jpg"}


def test_export_activity_traversal_400(export_env: Path):
    with pytest.raises(HTTPException) as exc:
        act_route.api_export_activity("proj1", "../secret", user=ADMIN)
    assert exc.value.status_code == 400


def test_export_activity_forbidden_403(export_env: Path):
    with pytest.raises(HTTPException) as exc:
        act_route.api_export_activity("proj1", "01-破冰活动-社区", user=NO_ACCESS)
    assert exc.value.status_code == 403
