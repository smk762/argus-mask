"""Tests for _StepJob optional status and RestDefine bounds in the editor API contract."""

from __future__ import annotations

import json
from pathlib import Path

from starlette.testclient import TestClient

from argus_mask.config import EditorSettings, Settings
from argus_mask.editor.app import create_editor_app
from argus_mask.editor.replies import SourceJob

SCHEMA = Path(__file__).resolve().parent.parent / "schema" / "editor-api.openapi.json"


def test_step_job_validates_without_status() -> None:
    job = SourceJob.model_validate(
        {
            "id": "j1",
            "build": "b1",
            "state": "queued",
            "stage": "waiting",
            "error": None,
            "seconds": 0.0,
            "step": "source",
            "kind": "generate",
            "candidate": None,
            "candidates": [],
        }
    )
    assert job.status is None


def test_rest_define_bounds_match_rest_set(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    ed = EditorSettings(blender_user=tmp_path / "b", recordings_dir=tmp_path / "r", voices_dir=tmp_path / "v")
    client = TestClient(create_editor_app(Settings(assets_dir=tmp_path / "assets"), ed))
    assert client.put("/expressions/sets/calm", json={"life": 5.0, "weights": {}}).status_code == 422
    assert client.put("/expressions/sets/calm", json={"life": 1.0, "weights": {"browInnerUp": 2.0}}).status_code == 422
    assert client.put("/expressions/sets/calm", json={"life": 1.5, "weights": {"browInnerUp": 0.5}}).status_code == 200

    spec = json.loads(SCHEMA.read_text(encoding="utf-8"))
    rest_define = spec["components"]["schemas"]["RestDefine"]["properties"]
    assert rest_define["life"]["minimum"] == 0.0
    assert rest_define["life"]["maximum"] == 2.0
    assert rest_define["weights"]["additionalProperties"]["minimum"] == 0.0
    assert rest_define["weights"]["additionalProperties"]["maximum"] == 1.0
