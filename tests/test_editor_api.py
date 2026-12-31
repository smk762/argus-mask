"""The editor's HTTP API as a published contract (#216): the committed OpenAPI is current and covers the pages."""

from __future__ import annotations

import inspect
import json
import os
import re
import typing
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from starlette.responses import FileResponse, JSONResponse, Response

from argus_mask.config import EditorSettings, Settings
from argus_mask.editor.api import EDITOR_API_VERSION, SUPPORTED_EDITOR_API_MAJORS, render_editor_api
from argus_mask.editor.app import create_editor_app
from argus_mask.models import ModelFile, Provenance

REPO = Path(__file__).resolve().parent.parent
SCHEMA = REPO / "schema" / "editor-api.openapi.json"
PAGE = REPO / "src" / "argus_mask" / "editor" / "page"
VIEWER = REPO / "src" / "argus_mask" / "viewer"
# Served by cortex's install_health, outside the app's OpenAPI: its shape is cortex's ServiceHealth.
OUTSIDE = {"/health"}
_START = re.compile(r"""(['"`])\.?(?=/[A-Za-z])""")
# A segment chosen at run time that spells a fixed segment of a route, not a parameter: a guided build's step.
RUN_TIME = {"/guided/{}/candidates/{}/{}"}
# What follows a path in a call that says its method: json/reach options, or voices.js's post() helper.
_OPTIONS = re.compile(r"""\s*,\s*\{\s*method:\s*'([A-Z]+)'""")
_POST = re.compile(r"""\bpost\(\s*$""")


def _literal(source: str, start: int, quote: str) -> tuple[str, int] | None:
    """The string from *start* to its closing *quote*, each ``${...}`` (which may hold strings and templates of its
    own) as ``${}``, and where it ends. None if it is not a path: a line or the file ends first."""
    out, depth, at = "", 0, start
    while at < len(source):
        char = source[at]
        if quote == "`" and source.startswith("${", at):
            out, depth, at = out if depth else out + "${}", depth + 1, at + 2
            continue
        if depth:
            depth += {"{": 1, "}": -1}.get(char, 0)
        elif char == quote:
            return out, at + 1
        elif char.isspace():
            return None
        else:
            out += char
        at += 1
    return None


def _called(source: str) -> set[str]:
    """Every path a page script names, query dropped: a quoted or template string starting with ``/`` or ``./``."""
    found = (_literal(source, m.end(), m.group(1)) for m in _START.finditer(source))
    return {literal[0].split("?")[0] for literal in found if literal}


def _requests(source: str) -> set[tuple[str, str]]:
    """The method and path of every call in *source* that says its method."""
    out = set()
    for m in _START.finditer(source):
        literal = _literal(source, m.end(), m.group(1))
        if literal is None:
            continue
        options = _OPTIONS.match(source, literal[1])
        method = options.group(1) if options else "POST" if _POST.search(source, 0, m.start()) else None
        if method:
            out.add((method.lower(), literal[0].split("?")[0]))
    return out


def _is_file_under(root: Path, rel: str) -> bool:
    parts = Path(rel).parts
    if not parts or ".." in parts:
        return False
    resolved_root = root.resolve()
    candidate = (resolved_root / rel).resolve()
    return candidate.is_relative_to(resolved_root) and candidate.is_file()


def _served_as_files(called: str) -> bool:
    """Whether *called* is one of the page's own files or the viewer's: static mounts, which OpenAPI does not list."""
    if called.startswith("/viewer/"):
        return _is_file_under(VIEWER, called.removeprefix("/viewer/"))
    return _is_file_under(PAGE, called.lstrip("/"))


def test_served_as_files_checks_viewer_files_and_rejects_traversal() -> None:
    assert _served_as_files("/viewer/look.js")
    assert not _served_as_files("/viewer/nonexistent-endpoint")
    assert not _served_as_files("/viewer/../editor/app.py")
    assert not _served_as_files("/../app.py")


def _covered(called: str, paths: list[str]) -> bool:
    """Whether a route exists for *called*. A ``${...}`` that is a whole segment is an id: it fills a route's
    parameter, never one of its fixed segments (except where ``RUN_TIME`` says so)."""
    # Two in a row fill one segment between them (an id, then an optional query string held in a variable).
    called = re.sub(r"(\$\{[^}]*\})+", "{}", called)
    # One that follows text in its segment may be empty, or another segment (a model's file name).
    tail = re.search(r"(?<=[^/}])\{\}", called)
    forms = [called] if tail is None else [called[: tail.start()] + end + called[tail.end() :] for end in ("", "/{}")]
    for path in paths:
        template = re.sub(r"\{[^}]+\}", "{}", path)
        # A parameter takes any one segment: a name written out, or a ``{}``.
        route = re.compile(re.escape(template).replace(re.escape("{}"), "[^/]+"))
        for form in forms:
            if form in RUN_TIME:
                if re.fullmatch(
                    re.escape(form).replace(re.escape("{}"), "[^/]+"), path.replace("{", "").replace("}", "")
                ):
                    return True
            elif route.fullmatch(form):
                return True
    return False


def test_the_committed_editor_api_is_current() -> None:
    assert SCHEMA.read_text(encoding="utf-8") == render_editor_api(), "run `make schema` and commit the result"


def test_the_api_carries_its_own_version() -> None:
    document = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert document["info"]["version"] == EDITOR_API_VERSION
    assert EDITOR_API_VERSION.split(".")[0] in SUPPORTED_EDITOR_API_MAJORS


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


def test_every_call_that_names_a_method_has_it_in_the_api() -> None:
    paths = json.loads(SCHEMA.read_text(encoding="utf-8"))["paths"]
    calls = [
        (script.name, method, called)
        for script in sorted(PAGE.glob("*.js"))
        for method, called in _requests(script.read_text(encoding="utf-8"))
        if called not in OUTSIDE
    ]
    missing = [
        f"{name}: {method.upper()} {called}"
        for name, method, called in calls
        if not _covered(called, [path for path, operations in paths.items() if method in operations])
    ]
    assert not missing, f"not in schema/editor-api.openapi.json: {sorted(missing)}"
    assert len(calls) > 20 and {"post", "put", "delete"} <= {method for _, method, _ in calls}  # the scan found them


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
        if isinstance(route, APIRoute) and route.include_in_schema:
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
    # an id never spells a route's fixed segment
    assert not _covered("/voice/${id}", ["/voice/state", "/voice/{job_id}/stop"])
    assert _covered("/voice/${id}", ["/voice/{voice_id}"])
    assert _covered("/face/${id}/model${framing}", ["/face/{face_id}/model"])


def test_the_viewers_scripts_are_not_in_the_api() -> None:
    paths = json.loads(SCHEMA.read_text(encoding="utf-8"))["paths"]
    assert not [path for path in paths if path.startswith("/viewer")]


_HTTP_METHODS = frozenset({"get", "put", "post", "delete", "patch", "options", "head", "trace"})


def _check_change_security(paths: dict[str, dict]) -> list[str]:
    bad: list[str] = []
    for path, operations in paths.items():
        for method, operation in operations.items():
            if method not in _HTTP_METHODS:
                continue
            security = operation.get("security")
            if method == "get":
                if security is not None:
                    bad.append(f"{method} {path}")
            elif not (
                isinstance(security, list)
                and bool(security)
                and all(isinstance(req, dict) and bool(req) for req in security)
            ):
                bad.append(f"{method} {path}")
    return bad


def test_every_change_says_it_may_need_the_token() -> None:
    paths = json.loads(SCHEMA.read_text(encoding="utf-8"))["paths"]
    assert _check_change_security(paths) == []


def test_change_security_check_ignores_path_metadata_and_rejects_empty_security() -> None:
    sample = {
        "/items/{id}": {
            "summary": "Item routes",
            "parameters": [{"name": "id", "in": "path", "required": True}],
            "get": {"responses": {"200": {"description": "ok"}}},
            "delete": {"security": [{"editorToken": []}], "responses": {"204": {"description": "ok"}}},
            "post": {"security": [], "responses": {"200": {"description": "ok"}}},
            "put": {"security": [{}, {"editorToken": []}], "responses": {"200": {"description": "ok"}}},
        }
    }
    assert _check_change_security(sample) == ["post /items/{id}", "put /items/{id}"]


def test_a_refusal_may_be_a_sentence_in_the_contract() -> None:
    schemas = json.loads(SCHEMA.read_text(encoding="utf-8"))["components"]["schemas"]
    detail = schemas["HTTPValidationError"]["properties"]["detail"]
    assert {alternative["type"] for alternative in detail["anyOf"]} == {"array", "string"}


def test_a_recording_is_listed_with_every_type_it_is_sent_as() -> None:
    operation = json.loads(SCHEMA.read_text(encoding="utf-8"))["paths"]["/recordings/{name}"]["get"]
    sent = {"video/mp4", "video/webm", "audio/wav", "application/x-ndjson"}
    assert set(operation["responses"]["200"]["content"]) == sent


@pytest.mark.parametrize("name", ["ARGUS_MASK_LAM_TIMEOUT_S", "ARGUS_GPU_COORDINATOR", "ARGUS_MASK_CURATOR_URL"])
def test_a_malformed_setting_does_not_stop_the_render(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(name, "abc")
    assert render_editor_api() == SCHEMA.read_text(encoding="utf-8")
    assert os.environ[name] == "abc"  # put back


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


def _required_in(schema: object, schemas: dict, where: str, seen: set[str]) -> Iterator[tuple[str, str]]:
    """(where, property) for every property required in *schema*, inline or by ``$ref``, however deep."""
    if isinstance(schema, list):
        for item in schema:
            yield from _required_in(item, schemas, where, seen)
    elif isinstance(schema, dict):
        if isinstance(ref := schema.get("$ref"), str):
            name = ref.rsplit("/", 1)[1]
            if name not in seen:
                seen.add(name)
                yield from _required_in(schemas[name], schemas, name, seen)
        if isinstance(names := schema.get("required"), list):
            yield from ((where, name) for name in names)
        for value in schema.values():
            yield from _required_in(value, schemas, where, seen)


def _derived_required_by_a_request(document: dict) -> list[tuple[str, str]]:
    found = []
    for path, operations in document["paths"].items():
        for method, operation in operations.items():
            body = operation.get("requestBody") if isinstance(operation, dict) else None
            required = _required_in(body, document["components"]["schemas"], f"{method} {path}", set())
            found += [(where, name) for where, name in required if name in {"cleared", "disclosure", "demo_ready"}]
    return found


def test_no_request_requires_derived_provenance() -> None:
    document = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert _derived_required_by_a_request(document) == []
    # And it would be seen: by reference, and written inline.
    schemas, paths = document["components"]["schemas"], document["paths"]
    schemas["Provenance"]["required"].append("cleared")
    body = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/FaceManifest"}}}}
    paths["/build"]["post"]["requestBody"] = body
    inline = {"type": "object", "properties": {"provenance": {"type": "object", "required": ["disclosure"]}}}
    paths["/guided"]["post"]["requestBody"] = {"content": {"application/json": {"schema": inline}}}
    assert _derived_required_by_a_request(document) == [("Provenance", "cleared"), ("post /guided", "disclosure")]


@pytest.mark.parametrize("spelling", ["license", "licence"])
def test_the_contract_takes_the_spellings_the_model_takes(spelling: str) -> None:
    """The document refuses a property it does not list, so what the model reads must be listed."""
    sent = {"kind": "stock", "source": "a kit", spelling: "CC0"}
    assert Provenance(**sent).license == "CC0"
    provenance = json.loads(SCHEMA.read_text(encoding="utf-8"))["components"]["schemas"]["Provenance"]
    assert provenance["additionalProperties"] is False
    assert set(sent) <= set(provenance["properties"])


def test_the_contract_marks_derived_provenance_as_output_only() -> None:
    provenance = json.loads(SCHEMA.read_text(encoding="utf-8"))["components"]["schemas"]["Provenance"]
    assert provenance["properties"]["cleared"]["readOnly"] is True
    assert set(provenance["required"]).isdisjoint({"cleared", "disclosure", "demo_ready"})
    assert "discarded" in provenance["description"]


def test_the_contract_binds_a_consented_voice_to_its_release() -> None:
    source = json.loads(SCHEMA.read_text(encoding="utf-8"))["components"]["schemas"]["VoiceCreate"]["properties"][
        "source"
    ]
    clauses = source.get("allOf") or []
    consented = next(c for c in clauses if c.get("if", {}).get("properties", {}).get("kind") == {"const": "consented"})
    assert set(consented["then"]["required"]) >= {"release_sha256", "speaker"}
    assert consented["then"]["properties"]["release_sha256"]["pattern"] == "^[0-9a-f]{64}$"
    wanted = ["generated", "own", "consented"]
    confirmed = next(c for c in clauses if c.get("if", {}).get("properties", {}).get("kind", {}).get("enum") == wanted)
    assert confirmed["then"]["properties"]["confirmed"] == {"const": True}


def _fits(rule: dict, value: dict) -> bool:
    """Whether *value* fits *rule*, for the few keywords ModelFile's rules use."""
    if "allOf" in rule and not all(_fits(clause, value) for clause in rule["allOf"]):
        return False
    if "if" in rule:
        branch = rule["then"] if _fits(rule["if"], value) else rule.get("else")
        if branch is not None and not _fits(branch, value):
            return False
    if any(name not in value for name in rule.get("required", [])):
        return False
    for name, field in rule.get("properties", {}).items():
        if name in value and (
            ("const" in field and value[name] != field["const"])
            or ("pattern" in field and not re.search(field["pattern"], value[name]))
            or (field.get("type") == "null" and value[name] is not None)
        ):
            return False
    return True


@pytest.mark.parametrize("file", ["head.glb", "head.zip", "a.zip.glb", "headzip"])
@pytest.mark.parametrize("model_format", [None, "gltf", "lam-splat"])
def test_the_contract_ties_a_model_s_format_to_its_file_as_the_model_does(file: str, model_format: str | None) -> None:
    sent = {"file": file, "sha256": "0" * 64} | ({"format": model_format} if model_format else {})
    try:
        ModelFile(**sent)
        taken = True
    except ValueError:
        taken = False
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))["components"]["schemas"]["ModelFile"]
    assert _fits(schema, sent) is taken
    assert not _fits(schema, {**sent, "file": "head.zip", "format": "lam-splat", "splats": {}})  # a mesh's only


def test_every_model_format_binds_to_its_own_suffix(monkeypatch: pytest.MonkeyPatch) -> None:
    from argus_mask import models

    monkeypatch.setitem(models.MODEL_SUFFIXES, "obj", ".obj")
    model_schema = json.loads(render_editor_api())["components"]["schemas"]["ModelFile"]
    rules = (
        {"allOf": model_schema["allOf"]}
        if "allOf" in model_schema
        else {k: model_schema[k] for k in ("if", "then", "else") if k in model_schema}
    )

    assert _fits(rules, {"file": "head.obj", "format": "obj"})
    assert not _fits(rules, {"file": "head.glb", "format": "obj"})
    assert _fits(rules, {"file": "head.glb", "format": "gltf"})
    assert _fits(rules, {"file": "head.glb"})
    assert not _fits(rules, {"file": "head.obj"})
    assert _fits(rules, {"file": "head.zip", "format": "lam-splat"})
    assert not _fits(rules, {"file": "head.zip", "format": "lam-splat", "splats": {}})


@pytest.mark.parametrize(
    ("route", "name"), [("/guided/{build_id}/file/{file_path}", "file_path"), ("/face/{face_id}/model/{file}", "file")]
)
def test_the_contract_says_which_files_a_file_route_gives(route: str, name: str) -> None:
    parameters = json.loads(SCHEMA.read_text(encoding="utf-8"))["paths"][route]["get"]["parameters"]
    described = next(p for p in parameters if p["name"] == name)["description"]
    assert "names" in described and "404" in described


def test_get_voices_documents_the_origin_check_on_a_caller_named_host() -> None:
    operation = json.loads(SCHEMA.read_text(encoding="utf-8"))["paths"]["/voices"]["get"]
    headers = {p["name"] for p in operation["parameters"] if p.get("in") == "header"}
    assert {"Origin", "Sec-Fetch-Site", "X-Argus-Mask"} <= headers
    assert "403" in operation["responses"]


def _untyped(schema: dict | bool) -> bool:
    """Whether *schema* says nothing of what is in it: any object, or a list or dict of any object."""
    if isinstance(schema, bool):
        return schema
    if "$ref" in schema or "oneOf" in schema or "anyOf" in schema or "properties" in schema:
        return False
    if schema.get("type") == "array":
        return _untyped(schema.get("items", {}))
    if schema.get("type") == "object":
        return _untyped(schema.get("additionalProperties", True))
    return "type" not in schema


def test_untyped_handles_boolean_additional_properties() -> None:
    assert not _untyped({"type": "object", "additionalProperties": False})
    assert _untyped({"type": "object", "additionalProperties": True})


def test_every_answer_says_what_is_in_it() -> None:
    """A route that answers with a plain dict documents only that it answers (#376): give it a model (replies.py)."""
    paths = json.loads(SCHEMA.read_text(encoding="utf-8"))["paths"]
    answers = [
        (f"{method.upper()} {path}", media["schema"])
        for path, operations in paths.items()
        for method, operation in operations.items()
        for code, response in operation["responses"].items()
        if code.startswith("2")
        for media in response.get("content", {}).values()
    ]
    assert len(answers) > 60
    assert [where for where, schema in answers if _untyped(schema)] == []


def test_an_answer_with_an_unlisted_field_fails_the_tests_and_still_reaches_a_client(monkeypatch) -> None:
    from argus_mask.editor.replies import Removed, Reply

    with pytest.raises(ValueError, match=r"Removed does not list \['also'\]"):
        Removed.model_validate({"removed": "a", "also": 1})
    monkeypatch.setattr(Reply, "strict", False)  # as the editor runs
    assert Removed.model_validate({"removed": "a", "also": 1}).model_dump() == {"removed": "a", "also": 1}


def test_scene_and_rest_write_surfaces_constrain_names() -> None:
    """Scene and rest-set names accepted on write carry the same name grammar as the service's own checks."""
    from argus_mask.models import FACE_ID_PATTERN, SCENE_NAME_PATTERN

    spec = json.loads(SCHEMA.read_text(encoding="utf-8"))
    schemas = spec["components"]["schemas"]
    for model_name in ("SceneChoice", "GuidedScene"):
        str_branch = next(b for b in schemas[model_name]["properties"]["scene"]["anyOf"] if b.get("type") == "string")
        assert str_branch.get("pattern") == SCENE_NAME_PATTERN
    rest_branch = next(b for b in schemas["RestChoice"]["properties"]["set"]["anyOf"] if b.get("type") == "string")
    assert rest_branch.get("pattern") == FACE_ID_PATTERN
    for method in ("put", "delete"):
        params = spec["paths"]["/expressions/sets/{name}"][method]["parameters"]
        name_param = next(p for p in params if p["name"] == "name")
        assert name_param["schema"].get("pattern") == FACE_ID_PATTERN
