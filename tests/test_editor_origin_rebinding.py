"""ADR-0011 loopback write protection: foreign origins and DNS rebinding hosts are refused without a token."""

from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from argus_mask.config import EditorSettings, Settings
from argus_mask.editor.app import create_editor_app


def test_loopback_without_token_refuses_unlisted_origin_and_rebinding_host(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    ed = EditorSettings(
        blender_user=tmp_path / "b",
        recordings_dir=tmp_path / "r",
        voices_dir=tmp_path / "v",
        ui_origins=("https://mask-editor.example.org",),
    )
    client = TestClient(create_editor_app(Settings(assets_dir=tmp_path / "assets"), ed))

    # Foreign unlisted origin is refused
    foreign = client.put("/favourites/nobody", json={"on": False}, headers={"origin": "https://evil.example"})
    assert foreign.status_code == 403

    # DNS-rebinding Host header is refused
    rebind = client.put(
        "/favourites/nobody",
        json={"on": False},
        headers={"host": "evil.example:8111", "origin": "http://evil.example:8111"},
    )
    assert rebind.status_code == 403


def test_a_rebound_host_reads_nothing_from_the_editor(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    ed = EditorSettings(blender_user=tmp_path / "b", recordings_dir=tmp_path / "r", voices_dir=tmp_path / "v")
    settings = Settings(assets_dir=tmp_path / "assets", trusted_hosts=("listed.example",))
    client = TestClient(create_editor_app(settings, ed))
    for path in ("/", "/health", "/library", "/openapi.json"):
        refused = client.get(path, headers={"host": "evil.example:8111"})
        assert (refused.status_code, refused.json()) == (403, {"detail": "untrusted Host"}), path
    for host in ("127.0.0.1:8111", "localhost", "mask", "argus-mask:8111", "listed.example"):
        assert client.get("/openapi.json", headers={"host": host}).status_code == 200, host
