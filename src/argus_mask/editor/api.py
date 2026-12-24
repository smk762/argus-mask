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
import tempfile
from collections.abc import Iterator
from pathlib import Path

EDITOR_API_VERSION = "1.0"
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
