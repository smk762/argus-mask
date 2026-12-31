"""Contract tests for voice write origin documentation and non-anonymous write security."""

from __future__ import annotations

import json
from pathlib import Path

from starlette.testclient import TestClient

from argus_mask.config import EditorSettings, Settings
from argus_mask.editor.app import create_editor_app

SCHEMA = Path(__file__).resolve().parent.parent / "schema" / "editor-api.openapi.json"


def test_voice_writes_document_and_enforce_origin_check_on_tts_url(tmp_path: Path) -> None:
    spec = json.loads(SCHEMA.read_text(encoding="utf-8"))
    for path, method in (
        ("/voice/{voice_id}", "delete"),
        ("/voice/create", "post"),
        ("/voice/generate", "post"),
        ("/voice/try", "post"),
    ):
        op = spec["paths"][path][method]
        assert "origin check" in (op.get("description") or "").lower(), f"{method} {path}"
        assert "403" in op["responses"], f"{method} {path}"

    (tmp_path / "assets").mkdir()
    ed = EditorSettings(blender_user=tmp_path / "b", recordings_dir=tmp_path / "r", voices_dir=tmp_path / "v")
    client = TestClient(create_editor_app(Settings(assets_dir=tmp_path / "assets"), ed))
    path = "/voice/v1?tts_url=http://127.0.0.1:9/synthesise"
    control = client.delete(path, headers={"sec-fetch-site": "same-origin"})
    assert control.status_code == 404

    res = client.delete(path, headers={"origin": "https://evil.example", "sec-fetch-site": "cross-site"})
    assert res.status_code == 403
    assert "origin" in res.json()["detail"].lower()


def test_mutating_operations_do_not_declare_anonymous_security() -> None:
    spec = json.loads(SCHEMA.read_text(encoding="utf-8"))
    for path, operations in spec["paths"].items():
        for method, op in operations.items():
            if method in ("post", "put", "patch", "delete"):
                security = op.get("security")
                assert security == [{"editorToken": []}], f"{method} {path}: {security}"
