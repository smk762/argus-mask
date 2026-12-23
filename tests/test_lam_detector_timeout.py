"""lam/'s calls to the MediaPipe detector (landmarks/detect.py, run in its own environment) end: one that hangs is
stopped and reported, where it held the head build or the likeness score for ever."""

from __future__ import annotations

import importlib
import sys
import time
from pathlib import Path

import pytest

LAM = Path(__file__).resolve().parents[1] / "lam"
MODULES = ("frontend", "likeness", "fit_rest", "fit_shape", "ibug68")


@pytest.fixture
def stuck(tmp_path, monkeypatch):
    """lam/ on the path, with a detector's python that never answers; *load* imports a lam module set up that way."""
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\nexec sleep 60\n")
    python.chmod(0o755)
    monkeypatch.setenv("ARGUS_MEDIAPIPE_PYTHON", str(python))
    monkeypatch.setenv("ARGUS_LAM_MODELS", str(tmp_path))
    monkeypatch.syspath_prepend(str(LAM))
    monkeypatch.syspath_prepend(str(LAM / "landmarks"))
    for name in MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)

    def load(name: str):
        module = importlib.import_module(name)
        monkeypatch.setattr(module, "DETECT_TIMEOUT_S", 0.3)  # a module with no limit has none to shorten
        return module

    yield load
    for name in MODULES:
        sys.modules.pop(name, None)


def test_the_tracker_s_landmarks_stop_a_detector_that_hangs(stuck, tmp_path) -> None:
    frontend = stuck("frontend")
    began = time.monotonic()
    with pytest.raises(RuntimeError, match=r"gave no answer for .*crop\.png in 0\.3 s .* build the head again"):
        frontend.landmarks(str(tmp_path / "crop.png"))
    assert time.monotonic() - began < 30


def test_the_likeness_score_stops_a_detector_that_hangs(stuck, tmp_path) -> None:
    likeness = stuck("likeness")
    began = time.monotonic()
    with pytest.raises(RuntimeError, match=r"gave no answer for 2 picture\(s\) in 0\.3 s .* score the head again"):
        likeness.detect([str(tmp_path / "portrait.png"), str(tmp_path / "head.png")])
    assert time.monotonic() - began < 30


def test_the_likeness_detector_failure_includes_diagnostics(tmp_path, monkeypatch) -> None:
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\necho 'missing model file' >&2\nexit 2\n")
    python.chmod(0o755)
    monkeypatch.setenv("ARGUS_MEDIAPIPE_PYTHON", str(python))
    monkeypatch.setenv("ARGUS_LAM_MODELS", str(tmp_path))
    monkeypatch.syspath_prepend(str(LAM))
    monkeypatch.syspath_prepend(str(LAM / "landmarks"))
    for name in MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    try:
        likeness = importlib.import_module("likeness")
        with pytest.raises(RuntimeError, match="missing model file"):
            likeness.detect([str(tmp_path / "portrait.png")])
    finally:
        for name in MODULES:
            sys.modules.pop(name, None)
