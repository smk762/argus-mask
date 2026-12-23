"""The editor's HTTP API as a published contract: the routes its pages use, for a UI that lives elsewhere (#216).

``schema/editor-api.openapi.json`` is the editor app's OpenAPI document under ``EDITOR_API_VERSION``, written by
``argus-mask schema`` and checked in CI (``--check``). Bump the version with the change: the minor for an addition
(a route, an optional field), the major when a route, a parameter or a field goes or changes meaning. The editor
reports the version on ``GET /health`` (``wire.editor_api``), so a UI can refuse an editor it does not know.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

EDITOR_API_VERSION = "1.0"
SUPPORTED_EDITOR_API_MAJORS = (1,)


def render_editor_api() -> str:
    """The OpenAPI document as committed: the same on every machine, whatever its settings or environment."""
    from argus_mask.config import EditorSettings, Settings
    from argus_mask.editor.app import create_editor_app

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = Settings(assets_dir=root / "assets")
        editor = EditorSettings(
            blender_user=root / "blender", recordings_dir=root / "recordings", voices_dir=root / "voices"
        )
        document = create_editor_app(settings, editor).openapi()
    return json.dumps(_same_everywhere(document), indent=2, sort_keys=True) + "\n"


def _same_everywhere(node: object) -> object:
    """Drop what only some FastAPI versions write, so CI (the newest) and a locked install render the same bytes:
    an upload is ``contentMediaType`` on all of them, and ``format: binary`` as well on some."""
    if isinstance(node, list):
        return [_same_everywhere(item) for item in node]
    if not isinstance(node, dict):
        return node
    upload = "contentMediaType" in node and node.get("format") == "binary"
    return {key: _same_everywhere(value) for key, value in node.items() if not (upload and key == "format")}
