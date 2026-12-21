"""The editor's HTTP API as a published contract (#216): the committed OpenAPI is current and covers the pages."""

from __future__ import annotations

import json
import re
from pathlib import Path

from argus_mask.editor.api import EDITOR_API_VERSION, SUPPORTED_EDITOR_API_MAJORS, render_editor_api

REPO = Path(__file__).resolve().parent.parent
SCHEMA = REPO / "schema" / "editor-api.openapi.json"
PAGE = REPO / "src" / "argus_mask" / "editor" / "page"
# Served by cortex's install_health, outside the app's OpenAPI: its shape is cortex's ServiceHealth.
OUTSIDE = {"/health"}
_LITERAL = re.compile(r"""(['"`])(/[A-Za-z][^'"`\s]*)\1""")
_FILLED = re.compile(r"\$\{[^}]*\}")


def _called(source: str) -> set[str]:
    """Every absolute path a page script names, query dropped: a quoted or template string starting with ``/``."""
    return {m.group(2).split("?")[0] for m in _LITERAL.finditer(source)}


def _covered(called: str, paths: list[str]) -> bool:
    """Whether a route exists for *called*. Each ``${...}`` stands for one or more characters of a segment, so it
    may fill a route's parameter or (a step's name, chosen at run time) spell one of its fixed segments."""
    # Two in a row fill one segment between them (an id, then an optional query string held in a variable).
    called = re.sub(r"(\$\{[^}]*\})+", "${}", called)
    pattern = re.compile(re.sub(r"\\\$\\\{\\\}", "[^/]+", re.escape(called)))
    return any(pattern.fullmatch(re.sub(r"\{[^}]+\}", "X", path)) for path in paths)


def test_the_committed_editor_api_is_current() -> None:
    assert SCHEMA.read_text(encoding="utf-8") == render_editor_api(), "run `make schema` and commit the result"


def test_the_api_carries_its_own_version() -> None:
    document = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert document["info"]["version"] == EDITOR_API_VERSION
    assert int(EDITOR_API_VERSION.split(".")[0]) in SUPPORTED_EDITOR_API_MAJORS


def test_every_route_a_page_calls_is_in_the_api() -> None:
    """A page that calls a route the contract does not name would break in a UI built against the contract."""
    paths = list(json.loads(SCHEMA.read_text(encoding="utf-8"))["paths"])
    missing = {
        f"{script.name}: {called}"
        for script in sorted(PAGE.glob("*.js"))
        for called in _called(script.read_text(encoding="utf-8"))
        if called not in OUTSIDE and not _covered(called, paths)
    }
    assert not missing, f"not in schema/editor-api.openapi.json: {sorted(missing)}"
    assert sum(len(_called(s.read_text(encoding="utf-8"))) for s in PAGE.glob("*.js")) > 40  # the scan found them


def test_a_route_the_api_lacks_is_caught() -> None:
    paths = ["/saved/{face_id}", "/guided/{build_id}/candidates/{candidate}/build"]
    assert _covered("/saved/${enc(id)}", paths)
    assert _covered("/guided/${a}/candidates/${b}/${step}", paths)
    assert _covered("/saved/${enc(id)}${only}", paths)
    assert not _covered("/saved/${enc(id)}/rename", paths)
    assert not _covered("/nowhere", paths)
