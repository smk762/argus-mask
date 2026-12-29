"""The editor's HTTP API as a published contract: the routes its pages use, for a UI that lives elsewhere (#216).

``schema/editor-api.openapi.json`` is the editor app's OpenAPI document under ``EDITOR_API_VERSION``, written by
``argus-mask schema`` and checked in CI (``--check``). Bump the version with the change: the minor for an addition
(a route, an optional field), the major when a route, a parameter or a field goes or changes meaning. The editor
reports the version on ``GET /health`` (``wire.editor_api``), so a UI can refuse an editor it does not know.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path

EDITOR_API_VERSION = "1.5"
SUPPORTED_EDITOR_API_MAJORS: tuple[str, ...] = ("1",)


def render_editor_api() -> str:
    """The OpenAPI document as committed: the same on every machine, whatever its settings or environment."""
    from argus_mask.config import EditorSettings, Settings
    from argus_mask.editor.app import create_editor_app

    with _no_settings(), tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = Settings(assets_dir=root / "assets")
        editor = EditorSettings(
            blender_user=root / "blender", recordings_dir=root / "recordings", voices_dir=root / "voices"
        )
        document = create_editor_app(settings, editor).openapi()
    schemas = document["components"]["schemas"]
    _bind_consent(schemas["Provenance"])
    _bind_model_format(schemas["ModelFile"])
    _derived_provenance_is_output_only(schemas["Provenance"])
    _list_the_licence_spelling(schemas["Provenance"])
    _document_voices_origin(document)
    _document_voice_write_origins(document)
    _document_token(document)
    _describe_refusals(schemas)
    return json.dumps(_same_everywhere(document), indent=2, sort_keys=True) + "\n"


@contextlib.contextmanager
def _no_settings() -> Iterator[None]:
    """The process without its Argus settings, in the environment or the suite file: the editor app reads many as it
    is built, none of them changes the API, and a malformed one would end the render."""
    saved = {name: os.environ.pop(name) for name in list(os.environ) if name.startswith("ARGUS_")}
    os.environ["ARGUS_ENV_FILE"] = "off"
    try:
        yield
    finally:
        del os.environ["ARGUS_ENV_FILE"]
        os.environ.update(saved)


def _describe_refusals(schemas: dict) -> None:
    """A 422 is FastAPI's list when the request does not validate, and a sentence when a route refuses it: FastAPI
    documents only the list. ``input`` and ``ctx`` are written by newer FastAPI versions only."""
    detail = schemas["HTTPValidationError"]["properties"]["detail"]
    if "anyOf" not in detail:
        title = detail.pop("title", "Detail")
        schemas["HTTPValidationError"]["properties"]["detail"] = {"anyOf": [detail, {"type": "string"}], "title": title}
    fields = schemas["ValidationError"]["properties"]
    fields.setdefault("ctx", {"title": "Context", "type": "object"})
    fields.setdefault("input", {"title": "Input"})


def _bind_consent(provenance: dict) -> None:
    """What ``Provenance`` requires of a consented face, for whoever validates by the schema: pydantic does not write
    a model validator into it. Added here, not on the model: ``models.py`` is what the demo's clips are pinned to."""
    from argus_mask.models import SHA256_PATTERN

    provenance["if"] = {"properties": {"kind": {"const": "consented"}}, "required": ["kind"]}
    provenance["then"] = {
        "properties": {"release_sha256": {"type": "string", "pattern": SHA256_PATTERN}, "subject": {"minLength": 1}},
        "required": ["release_sha256", "subject"],
    }


def _bind_model_format(model: dict) -> None:
    """What ``ModelFile`` requires of a format: its own file suffix, and bound splats on a mesh only. Added here as
    :func:`_bind_consent`'s rule is, and for the same reason. No format is the default, ``gltf``."""
    from argus_mask.models import MODEL_SUFFIXES

    ends = {name: {"pattern": re.escape(suffix) + "$"} for name, suffix in MODEL_SUFFIXES.items()}
    clauses = []
    for name, end in ends.items():
        condition: dict[str, object] = {"properties": {"format": {"const": name}}}
        if name != "gltf":
            condition["required"] = ["format"]
        then_props: dict[str, object] = {"file": end}
        if name == "lam-splat":
            then_props["splats"] = {"type": "null"}
        clauses.append({"if": condition, "then": {"properties": then_props}})
    model["allOf"] = clauses


def _derived_provenance_is_output_only(provenance: dict) -> None:
    """``cleared``, ``disclosure`` and ``demo_ready`` are computed on the way out. Listing them as required made a
    client send values the server discards. They stay ``readOnly``; a request may omit them."""
    derived = ("cleared", "disclosure", "demo_ready")
    provenance["required"] = [name for name in provenance.get("required", []) if name not in derived]
    note = " A request may omit ``cleared``, ``disclosure`` and ``demo_ready``; any supplied value is discarded."
    description = provenance.get("description") or ""
    if note.strip() not in description:
        provenance["description"] = description + note


def _list_the_licence_spelling(provenance: dict) -> None:
    """``Provenance`` reads ``licence`` for ``license`` before it validates, and the document says so while refusing any
    property it does not list: list it. Written in, never sent out. Added here, not on the model, as above."""
    provenance["properties"]["licence"] = {
        "deprecated": True,
        "description": "Another spelling of ``license``, read as it. Where both are given they must agree.",
        "title": "Licence",
        "type": "string",
        "writeOnly": True,
    }


def _document_token(document: dict) -> None:
    """Every change requires ``ARGUS_MASK_EDITOR_TOKEN`` when set (and always off loopback). On loopback with no
    token set, only same-origin writes are accepted (``GET /health``: ``api_token_required``). The check is an
    app-wide dependency, which FastAPI leaves out."""
    document["components"]["securitySchemes"] = {
        "editorToken": {
            "type": "http",
            "scheme": "bearer",
            "description": (
                "ARGUS_MASK_EDITOR_TOKEN, required for every write when configured and whenever the editor is bound "
                "off loopback. On loopback with no token configured, only same-origin writes are accepted "
                "(see GET /health api_token_required)."
            ),
        }
    }
    for operations in document["paths"].values():
        for method, operation in operations.items():
            if method in ("post", "put", "patch", "delete"):
                operation["security"] = [{"editorToken": []}]
                operation["responses"]["401"] = {
                    "description": "The editor has a token and the request does not carry it"
                }


def _document_voice_write_origins(document: dict) -> None:
    """Voice writes that accept a caller-named ``tts_url`` enforce the same origin guard as ``GET /voices``."""
    note = (
        " A caller-named ``tts_url`` outside the configured TTS services takes the same origin check as "
        "``GET /voices`` (cross-site origins are refused with 403)."
    )
    targets = (
        ("/voice/{voice_id}", "delete"),
        ("/voice/create", "post"),
        ("/voice/generate", "post"),
        ("/voice/try", "post"),
    )
    for path, method in targets:
        operation = document["paths"][path][method]
        desc = operation.get("description") or ""
        if "origin check" not in desc:
            operation["description"] = desc + note
        operation.setdefault("responses", {}).setdefault(
            "403",
            {"description": "Another site may not name an unconfigured TTS host or write without an allowed origin."},
        )


def _document_voices_origin(document: dict) -> None:
    """``GET /voices?tts=`` reaches a host the caller names, after the same origin check the writes have. FastAPI
    does not list that check: name the headers it reads, and the 403 it answers with."""
    operation = document["paths"]["/voices"]["get"]
    parameters = operation.setdefault("parameters", [])
    named = {item.get("name") for item in parameters}
    headers = (
        (
            "Origin",
            "A browser Origin. Another site is refused when ``tts`` names a host.",
        ),
        (
            "Sec-Fetch-Site",
            "``cross-site`` is refused when ``tts`` names a host. ``same-origin`` or ``none`` is a sign the GET is not another site.",
        ),
        (
            "X-Argus-Mask",
            "A GET that names ``tts`` and sends neither Origin nor Sec-Fetch-Site must send this header: another site cannot set it without a preflight.",
        ),
    )
    for name, description in headers:
        if name not in named:
            parameters.append(
                {
                    "name": name,
                    "in": "header",
                    "required": False,
                    "schema": {"type": "string"},
                    "description": description,
                }
            )
    operation.setdefault("responses", {})["403"] = {
        "description": "Another site, or a GET that cannot show it is not another site, may not name a TTS host."
    }


def _same_everywhere(node: object) -> object:
    """Drop what only some FastAPI versions write, so CI (the newest) and a locked install render the same bytes:
    an upload is ``contentMediaType`` on newer ones, ``format: binary`` on older ones, and both on some."""
    if isinstance(node, list):
        return [_same_everywhere(item) for item in node]
    if not isinstance(node, dict):
        return node
    if node.get("format") == "binary" and node.get("type") == "string":
        node = {"contentMediaType": "application/octet-stream", **node}
        del node["format"]
    return {key: _same_everywhere(value) for key, value in node.items()}
