"""SUITE.md's "Need it? Use it" rows mask has adopted: each app is held to cortex's code, not a copy of it (#381)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from argus_cortex.server import WriteGuard
from argus_cortex.service import ServiceHealth
from starlette.testclient import TestClient

from argus_mask.config import EditorSettings, Settings
from argus_mask.editor.app import create_editor_app
from argus_mask.server.app import create_app

SRC = Path(__file__).resolve().parent.parent / "src" / "argus_mask"


@pytest.fixture(params=["server", "editor"])
def app(request, tmp_path):
    cfg = Settings(assets_dir=tmp_path / "assets")
    if request.param == "server":
        return create_app(cfg)
    ed = EditorSettings(
        blender_user=tmp_path / "blender", recordings_dir=tmp_path / "recordings", voices_dir=tmp_path / "voices"
    )
    return create_editor_app(cfg, ed)


def test_each_app_fences_its_writes_with_cortex_s_write_guard(app) -> None:
    assert WriteGuard in [m.cls for m in app.user_middleware]


def test_each_app_s_health_is_cortex_s_service_health(app) -> None:
    health = ServiceHealth.model_validate(TestClient(app).get("/health").json())
    assert health.service == "argus-mask"


def _names(path: Path) -> set[str]:
    """Every module imported and every dotted name used in *path*."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found |= {node.module, *(f"{node.module}.{a.name}" for a in node.names)}
        elif isinstance(node, ast.Attribute):
            found.add(ast.unparse(node))
    return found


def test_only_web_py_opens_a_url() -> None:
    """A peer is called through ``web.open_http`` (http and https only), never urllib's own opener or another client."""
    # drivers/a2f.py waits: it is one of the demo's ENGINE modules, so a change to it makes every clip stale.
    allowed = {"web.py", "drivers/a2f.py"}
    own = {"urllib.request.urlopen", "urllib.request.build_opener", "requests", "httpx"}
    modules = {p.relative_to(SRC).as_posix(): _names(p) for p in SRC.rglob("*.py")}
    wrong = {name: names & own for name, names in modules.items() if name not in allowed and names & own}
    assert wrong == {}


def test_a_peer_s_address_comes_from_cortex() -> None:
    """``peer_url`` is asked in one place, ``config._peer``, and it is asked."""
    asks = [str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if "argus_cortex.peers.peer_url" in _names(p)]
    assert asks == ["config.py"]
