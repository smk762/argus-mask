"""lam/portraits.py's batch survives one seed's failure: a failed download skips that seed, never the rest (#151)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

LAM = Path(__file__).resolve().parents[1] / "lam"
# What darkroom records for a passed image, its sha256 included: save() checks the download against it.
PASSED = {"outcome": "passed", "request": {"loras": []}, "image": {"sha256": hashlib.sha256(b"png").hexdigest()}}


@pytest.fixture
def portraits(monkeypatch):
    monkeypatch.syspath_prepend(str(LAM))
    sys.modules.pop("portraits", None)
    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    yield portraits
    sys.modules.pop("portraits", None)


def test_a_failed_image_download_skips_that_seed_and_the_batch_goes_on(portraits, monkeypatch, tmp_path, capsys):
    records = {1: {**PASSED, "id": "r1"}, 2: {**PASSED, "id": "r2"}}
    monkeypatch.setattr(portraits, "generate", lambda darkroom, prompt, seed, *rest: records[seed])
    fetched: list[str] = []

    def urlopen(url, timeout):
        fetched.append(url)
        if url.endswith("/r1"):
            raise urllib.error.URLError("connection reset")
        return contextlib.nullcontext(io.BytesIO(b"png"))

    monkeypatch.setattr(portraits, "open_http", urlopen)
    argv = ["portraits.py", "--subject", "an adult aged 30", "--seeds", "1,2", "--out", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", argv)
    portraits.main()
    assert fetched == ["http://localhost:8106/image/r1", "http://localhost:8106/image/r2"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2.generation.json", "2.png"]  # nothing half-written for 1
    assert (tmp_path / "2.png").read_bytes() == b"png"
    assert "1: skipped: could not fetch" in capsys.readouterr().err


def test_a_record_that_cannot_be_written_leaves_no_image(portraits, monkeypatch, tmp_path) -> None:
    """The image and its sidecar land together. A record that will not serialise leaves neither file."""
    monkeypatch.setattr(
        portraits,
        "open_http",
        lambda url, timeout: contextlib.nullcontext(io.BytesIO(b"png")),
    )
    record = {**PASSED, "id": "r1", "bad": {1}}
    with pytest.raises(portraits.DarkroomError, match="cannot be written"):
        portraits.save("http://darkroom:8106", 1, record, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_record_id_stays_one_path_segment_on_darkroom(portraits, monkeypatch, tmp_path) -> None:
    fetched: list[str] = []
    monkeypatch.setattr(
        portraits,
        "open_http",
        lambda url, timeout: fetched.append(url) or contextlib.nullcontext(io.BytesIO(b"png")),
    )
    portraits.save("http://darkroom:8106", 1, {**PASSED, "id": "../../x?y"}, tmp_path)
    assert fetched == ["http://darkroom:8106/image/..%2F..%2Fx%3Fy"]
    with pytest.raises(portraits.DarkroomError, match="no id"):
        portraits.save("http://darkroom:8106", 1, PASSED, tmp_path)


def test_a_failed_generation_request_is_a_skip_not_a_crash(portraits, monkeypatch, tmp_path, capsys) -> None:
    def refuse(url, timeout, **_):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(portraits, "open_http", refuse)
    with pytest.raises(portraits.DarkroomError, match="is darkroom up"):
        portraits.generate("http://darkroom:8106", "a prompt", 1, 64, 64, "default")
    # And the batch that asked: each seed is reported as skipped and the run ends normally, with nothing written.
    argv = ["portraits.py", "--subject", "an adult aged 30", "--seeds", "1,2", "--out", str(tmp_path / "out")]
    monkeypatch.setattr(sys, "argv", argv)
    portraits.main()
    said = capsys.readouterr()
    assert [line.split(":")[0:2] for line in said.err.splitlines()] == [["1", " skipped"], ["2", " skipped"]]
    assert "is darkroom up" in said.err and said.out == ""
    assert list((tmp_path / "out").iterdir()) == []
