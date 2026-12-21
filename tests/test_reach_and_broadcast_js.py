"""Focused Node checks for editor page helpers in ``reach.js`` and ``broadcast.js``."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parent.parent / "src" / "argus_mask" / "editor" / "page"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _node(script: str) -> object:
    run = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_broadcast_push_encodes_record_size_and_quality() -> None:
    """``record_size`` and ``record_quality`` in the push query string must be URL-encoded."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    start = source.index("$('push').addEventListener('submit',")
    end = source.index("\n});\n", start) + 4
    handler = source[start:end]
    out = _node(f"""
let submit;
const els = {{
  push: {{ addEventListener: (_t, fn) => {{ submit = fn; }} }},
  file: {{ files: [{{ name: 'a&b.wav' }}] }},
  'push-seed': {{ value: '3' }},
}};
const $ = (id) => els[id];
const face = 'head-1';
const recording = () => ({{ size: '1080x1920&x=1', quality: 'high#frag' }});
let seenUrl = '';
const json = (url) => {{ seenUrl = url; return Promise.resolve({{}}); }};
const start = (fn) => fn();
{handler}
submit({{ preventDefault() {{}} }});
console.log(JSON.stringify({{ seenUrl }}));
""")
    url = out["seenUrl"]
    assert "record_size=1080x1920%26x%3D1" in url, url
    assert "record_quality=high%23frag" in url, url


def test_detail_of_falls_back_to_http_status_when_detail_and_status_text_are_blank() -> None:
    """HTTP/2 replies carry empty statusText; blank detail must still yield a readable error message."""
    reach_url = (PAGE / "reach.js").as_uri()
    out = _node(f"""
import {{ detailOf, json }} from {json.dumps(reach_url)};
const a = detailOf({{}}, {{ status: 502, statusText: '' }});
const b = detailOf({{ detail: '' }}, {{ status: 400, statusText: '' }});
globalThis.fetch = async () => ({{ ok: false, status: 502, statusText: '', json: async () => {{ throw new Error('no json'); }} }});
let c = '';
try {{ await json('/fail'); }} catch (err) {{ c = err.message; }}
console.log(JSON.stringify({{ a, b, c }}));
""")
    assert out == {"a": "HTTP 502", "b": "HTTP 400", "c": "HTTP 502"}
