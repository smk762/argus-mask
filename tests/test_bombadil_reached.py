"""``demo/bombadil/reached.mjs``: the check that a walk saw each state spec.ts is about, run in node on a trace."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REACHED = Path(__file__).resolve().parent.parent / "demo" / "bombadil" / "reached.mjs"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

SEEN = {"playPressed": True, "playing": True, "caption": "hello", "scrub": {"value": 3}, "creditsOpen": True}


def _reached(tmp_path: Path, *pages: dict) -> subprocess.CompletedProcess:
    trace = tmp_path / "trace.jsonl"
    trace.write_text("".join(json.dumps({"metadata": {"snapshots": [{"value": page}]}}) + "\n" for page in pages))
    return subprocess.run(["node", str(REACHED), str(trace)], capture_output=True, text=True, timeout=60, check=False)


def test_a_walk_that_saw_every_state_passes(tmp_path) -> None:
    done = _reached(tmp_path, SEEN)
    assert done.returncode == 0, done.stderr
    assert "a caption showing 1, the scrubber moved 1" in done.stdout


def test_a_page_with_no_caption_or_scrubber_has_shown_neither(tmp_path) -> None:
    """A snapshot that leaves the fields out (undefined, not '' or null) is a state unseen, not a crash or a pass."""
    bare = {k: v for k, v in SEEN.items() if k not in ("caption", "scrub")}
    done = _reached(tmp_path, bare, {**bare, "scrub": None, "caption": ""})
    assert done.returncode == 1
    assert "TypeError" not in done.stderr, done.stderr
    assert "never saw a caption showing, the scrubber moved," in done.stderr
