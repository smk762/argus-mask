"""demo/make_clips.py: a clip id from clips.json stays under demo/clips."""

from __future__ import annotations

import json
import sys

import pytest

import demo.make_clips as make_clips


def test_a_clip_id_that_leaves_the_clips_directory_is_refused(tmp_path, monkeypatch) -> None:
    """main() already indexes every id in clips.json. One that leaves demo/clips must be refused there."""
    root = tmp_path / "demo"
    clips = root / "clips"
    clips.mkdir(parents=True)
    escaped = tmp_path / "secret"
    escaped.mkdir()
    (escaped / "clip.json").write_text("{}\n")
    (clips / "hello").mkdir()
    (clips / "hello" / "clip.json").write_text("{}\n")
    (root / "clips.json").write_text(json.dumps({"clips": [{"id": "../secret"}, {"id": "hello"}]}), encoding="utf-8")
    monkeypatch.setattr(make_clips, "HERE", root)
    monkeypatch.setattr(make_clips, "made_by", lambda: "test")
    monkeypatch.setattr(sys, "argv", ["make_clips", "--tts-url", "http://127.0.0.1:9", "--only", "none"])
    with pytest.raises(SystemExit, match="not a path under demo/clips"):
        make_clips.main()
    assert not (clips / "index.json").exists()
    assert (escaped / "clip.json").read_text(encoding="utf-8") == "{}\n"
