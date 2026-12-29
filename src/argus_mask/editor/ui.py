"""The editor's pages as a static site, for a web server other than the editor (docs/editor-ui.md, #377).

The copy holds the pages alone. The viewer's modules are loaded from the editor it is written for, through the import
map, so what a preview draws with is always what that editor's screens draw with.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from urllib.parse import urlsplit

PAGE_DIR = Path(__file__).resolve().parent / "page"
CONFIG = "config.js"
_LOCAL = "export const EDITOR = '';"
_MAPPED = '{ "imports": { '


class UiError(ValueError):
    """The site cannot be written, and why."""


def export_ui(out: Path, editor: str) -> int:
    """Write the site into *out*, for the editor at *editor*. Returns how many files it holds."""
    url = urlsplit(editor)
    if url.scheme not in ("http", "https") or not url.netloc or url.path not in ("", "/") or url.query or url.fragment:
        raise UiError(f"--editor {editor!r}: give the editor's origin, like https://mask.example.org:8111")
    if url.username or url.password or any(c in editor for c in "\"'<>\\` "):
        raise UiError(f"--editor {editor!r}: give the scheme, host and port alone")
    base = f"{url.scheme}://{url.netloc}"
    if out.exists() and any(out.iterdir()) and not (out / CONFIG).is_file():
        raise UiError(f"{out} holds something else: give a new or empty directory")
    shutil.copytree(PAGE_DIR, out, dirs_exist_ok=True)
    config = (PAGE_DIR / CONFIG).read_text(encoding="utf-8")
    (out / CONFIG).write_text(config.replace(_LOCAL, f"export const EDITOR = {json.dumps(base)};"), encoding="utf-8")
    for page in out.glob("*.html"):
        text = page.read_text(encoding="utf-8")
        # An import map also maps the URL a relative import resolves to: "./viewer/..." then comes from the editor.
        text = text.replace(_MAPPED, f'{_MAPPED}"./viewer/": "{base}/viewer/", ').replace(
            '": "./viewer/vendor/', f'": "{base}/viewer/vendor/'
        )
        page.write_text(text, encoding="utf-8")
    return sum(1 for p in out.rglob("*") if p.is_file())
