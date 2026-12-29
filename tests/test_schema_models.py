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
