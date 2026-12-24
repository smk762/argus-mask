"""The editor's HTTP API as a published contract (#216): the committed OpenAPI is current and covers the pages."""

from __future__ import annotations

import inspect
import json
import re
import typing
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from starlette.responses import FileResponse, JSONResponse, Response

from argus_mask.config import EditorSettings, Settings
from argus_mask.editor.api import EDITOR_API_VERSION, SUPPORTED_EDITOR_API_MAJORS, render_editor_api
from argus_mask.editor.app import create_editor_app

REPO = Path(__file__).resolve().parent.parent
SCHEMA = REPO / "schema" / "editor-api.openapi.json"
PAGE = REPO / "src" / "argus_mask" / "editor" / "page"
# Served by cortex's install_health, outside the app's OpenAPI: its shape is cortex's ServiceHealth.
OUTSIDE = {"/health"}
_START = re.compile(r"""(['"`])\.?(?=/[A-Za-z])""")


def _literal(source: str, start: int, quote: str) -> str | None:
    """The string from *start* to its closing *quote*, each ``${...}`` (which may hold strings and templates of its
    own) as ``${}``. None if it is not a path: a line or the file ends first."""
    out, depth, at = "", 0, start
    while at < len(source):
        char = source[at]
        if quote == "`" and source.startswith("${", at):
            out, depth, at = out if depth else out + "${}", depth + 1, at + 2
            continue
        if depth:
            depth += {"{": 1, "}": -1}.get(char, 0)
        elif char == quote:
            return out
        elif char.isspace():
            return None
        else:
            out += char
        at += 1
    return None


def _called(source: str) -> set[str]:
    """Every path a page script names, query dropped: a quoted or template string starting with ``/`` or ``./``."""
    found = (_literal(source, m.end(), m.group(1)) for m in _START.finditer(source))
    return {path.split("?")[0] for path in found if path}


def _served_as_files(called: str) -> bool:
    """Whether *called* is one of the page's own files, or vendored: static mounts, which OpenAPI does not list."""
    return called.startswith("/vendor/") or (PAGE / called.lstrip("/")).is_file()


def _covered(called: str, paths: list[str]) -> bool:
    """Whether a route exists for *called*. Each ``${...}`` stands for one or more characters of a segment, so it
    may fill a route's parameter or (a step's name, chosen at run time) spell one of its fixed segments."""
    # Two in a row fill one segment between them (an id, then an optional query string held in a variable).
    called = re.sub(r"(\$\{[^}]*\})+", "${}", called)
    pattern = re.escape(called).replace(re.escape("/${}"), "/[^/]+")
    # One that follows text in its segment may be empty, or another segment (a model's file name).
    pattern = re.compile(pattern.replace(re.escape("${}"), "(/?[^/]+)?"))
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
        if called not in OUTSIDE and not _served_as_files(called) and not _covered(called, paths)
    }
    assert not missing, f"not in schema/editor-api.openapi.json: {sorted(missing)}"
    assert sum(len(_called(s.read_text(encoding="utf-8"))) for s in PAGE.glob("*.js")) > 40  # the scan found them


def test_the_scan_reads_every_way_a_page_writes_a_path() -> None:
    def called(name: str) -> set[str]:
        return _called((PAGE / name).read_text(encoding="utf-8"))

    assert {"/packs", "/packs/${}/install", "/packs/jobs/${}"} <= called("packs.js")  # relative
    assert "/broadcast/push" in called("broadcast.js")  # quotes inside ${...}
    assert "/face/${}/model${}" in called("stage.js")  # a template inside ${...}


def _answers_a_file(route: APIRoute) -> bool:
    """Whether *route* says it answers with a response of its own: by its return annotation or its response_class."""
    try:
        ret = typing.get_type_hints(route.endpoint).get("return")
    except (NameError, TypeError):
        ret = route.endpoint.__annotations__.get("return")
    declared = getattr(route.response_class, "value", route.response_class)  # FastAPI wraps its default
    ret_name = str(ret) if ret is not None else ""
    return any(
        inspect.isclass(kind) and issubclass(kind, Response) and not issubclass(kind, JSONResponse)
        for kind in (ret, declared)
    ) or (ret_name.endswith("Response") and not ret_name.endswith("JSONResponse"))


@pytest.mark.parametrize("response_class", [FileResponse, Response])
def test_a_route_declaring_its_file_answer_by_response_class_is_checked(response_class: type[Response]) -> None:
    def endpoint() -> dict:
        return {}

    assert _answers_a_file(APIRoute("/x", endpoint, response_class=response_class))
    assert not _answers_a_file(APIRoute("/x", endpoint))


def test_a_file_answer_is_not_published_as_json() -> None:
    """A client generated from the contract would parse the WAV, picture or model as JSON."""
    document = json.loads(SCHEMA.read_text(encoding="utf-8"))
    checked = 0
    for route in create_editor_app(Settings(), EditorSettings()).routes:
        if isinstance(route, APIRoute):
            if not _answers_a_file(route):
                continue
            for method in route.methods:
                content = document["paths"][route.path_format][method.lower()]["responses"]["200"].get("content", {})
                assert content and "application/json" not in content, f"{method} {route.path}: say what it sends"
                checked += 1
    assert checked > 10


@pytest.mark.parametrize(
    ("method", "path", "media"),
    [
        ("post", "/broadcast/push", "audio/wav"),
        ("post", "/voice/check", "audio/wav"),
        ("put", "/thumb/{face_id}", "image/jpeg"),
    ],
)
def test_a_raw_upload_names_its_body(method: str, path: str, media: str) -> None:
    operation = json.loads(SCHEMA.read_text(encoding="utf-8"))["paths"][path][method]
    assert list(operation["requestBody"]["content"]) == [media]


def test_a_route_the_api_lacks_is_caught() -> None:
    paths = ["/saved/{face_id}", "/guided/{build_id}/candidates/{candidate}/build"]
    assert _covered("/saved/${enc(id)}", paths)
    assert _covered("/guided/${a}/candidates/${b}/${step}", paths)
    assert _covered("/saved/${enc(id)}${only}", paths)
    assert not _covered("/saved/${enc(id)}/rename", paths)
    assert not _covered("/nowhere", paths)


def test_guided_lookalike_at_matches_lookalike_at() -> None:
    """GuidedLookAlike.at must share LookAlike.at's YYYY-MM-DD length and pattern constraints."""
    wire = json.loads((REPO / "schema" / "mask-wire.schema.json").read_text(encoding="utf-8"))
    editor = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert (
        editor["components"]["schemas"]["GuidedLookAlike"]["properties"]["at"]
        == (wire["$defs"]["LookAlike"]["properties"]["at"])
    )


def test_the_contract_says_where_age_starts() -> None:
    schemas = json.loads(SCHEMA.read_text(encoding="utf-8"))["components"]["schemas"]
    age = schemas["Phenotype"]["properties"]["age"]
    assert str(age["minimum"]) in schemas["Phenotype"]["description"]


def test_the_contract_binds_a_consented_face_to_its_release() -> None:
    provenance = json.loads(SCHEMA.read_text(encoding="utf-8"))["components"]["schemas"]["Provenance"]
    assert provenance["if"]["properties"]["kind"] == {"const": "consented"}
    assert set(provenance["then"]["required"]) == {"release_sha256", "subject"}
    assert provenance["then"]["properties"]["release_sha256"]["type"] == "string"
