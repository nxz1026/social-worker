"""小区保安混沌实测回归守卫：空字节路径 400 + 超长速记 422。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

_REPO = Path(__file__).resolve().parent.parent
os.environ.setdefault("SOCIAL_WORK_ROOT", str(_REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x"
)
for _p in (str(_REPO), str(_REPO / "api")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from api.routes.feishu_field import FieldNoteCreateBody
from api.shared.paths import safe_rel_path


def test_safe_rel_path_rejects_null_byte(tmp_path):
    with pytest.raises(HTTPException) as ei:
        safe_rel_path(tmp_path, "a\x00.txt")
    assert ei.value.status_code == 400

    with pytest.raises(HTTPException) as ei2:
        safe_rel_path(tmp_path, "a%00.txt")
    assert ei2.value.status_code == 400


def test_field_note_rejects_giant_text():
    with pytest.raises(ValidationError):
        FieldNoteCreateBody(text="速" * 10001)
    ok = FieldNoteCreateBody(text="速" * 10000)
    assert len(ok.text) == 10000
