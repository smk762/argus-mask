"""Turn checks and measured limits (#170)."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from argus_mask.config import EditorSettings, Settings, TurnsSettings
from argus_mask.editor.app import create_editor_app
from argus_mask.editor.guided import Check, GuidedError, GuidedStore, StepResult
from argus_mask.editor.turns import TurnsError, TurnsJobs, analyze_synthetic, report_from
from argus_mask.turns import DEFAULT_GAP, measure_limits, synthetic_pose
from tests.helpers import settle


def _report(weak: bool):
    def capture(yaw: float, pitch: float) -> bytes:
        return synthetic_pose(320, 400, yaw=yaw, pitch=pitch, weak=weak)

    return measure_limits(capture, threshold=DEFAULT_GAP)


def test_weak_head_limits_near_splat01() -> None:
    """splat-01 gives out around 12° yaw and 7° back — within a few degrees."""
    report = _report(weak=True)
    assert report.limits.yaw is not None and 8 <= report.limits.yaw <= 14
    assert report.limits.pitch_up is not None and 5 <= report.limits.pitch_up <= 8
    assert any(s.gap >= DEFAULT_GAP and abs(s.yaw) >= 12 for s in report.scores)


def test_strong_head_holds_like_syn_w101() -> None:
    """syn-w101 holds about 20° yaw and 8° back."""
    report = _report(weak=False)
    assert report.limits.yaw is not None and report.limits.yaw >= 18
    assert report.limits.pitch_up is not None and report.limits.pitch_up >= 8


def _seed_build(store: GuidedStore, candidate: str = "c1") -> None:
    store.create("guide")
    portrait = store.keep("guide", "portrait", f"candidates/{candidate}/portrait.png", b"p")
    store.put("guide", StepResult(step="source", candidate=candidate, outputs=[portrait]))
    store.put(
        "guide",
        StepResult(
            step="portrait",
            candidate=candidate,
            checks=[Check(name="framing", verdict="passed")],
        ),
    )
    head = store.keep("guide", "head", f"candidates/{candidate}/head.zip", b"fake-zip")
    store.put(
        "guide",
        StepResult(
            step="build",
            candidate=candidate,
            checks=[Check(name="pipeline", verdict="passed")],
            outputs=[head],
        ),
    )


@pytest.mark.asyncio
async def test_turns_job_writes_limits(tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    store = GuidedStore(assets)
    _seed_build(store)
    jobs = TurnsJobs(
        store,
        TurnsSettings(script=None),
        analyze=analyze_synthetic(weak=True),
    )
    assert jobs.check() is None
    job = jobs.start("guide", "c1")
    await settle(job)
    assert job.state == "done"
    assert job.limits is not None
    assert 8 <= float(job.limits["yaw"]) <= 14
    result = store.load("guide").get("turns", "c1")
    assert result is not None and result.standing in ("passed", "advisory")
    assert "limits" in result.data


def test_editor_turns_route(tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    store = GuidedStore(assets)
    _seed_build(store)
    jobs = TurnsJobs(store, TurnsSettings(script=None), analyze=analyze_synthetic(weak=False))
    app = create_editor_app(
        Settings(assets_dir=assets, driver="energy"),
        EditorSettings(),
        turns=jobs,
    )
    with TestClient(app) as client:
        assert client.get("/guided").json()["turns"]["ready"] is True
        started = client.post("/guided/guide/candidates/c1/turns")
        assert started.status_code == 200
        job = started.json()
        for _ in range(100):
            job = client.get(f"/guided/guide/jobs/{job['id']}").json()
            if job["state"] not in ("queued", "running"):
                break
            time.sleep(0.02)
        assert job["state"] == "done"
        assert float(job["limits"]["yaw"]) >= 18


def test_a_head_with_no_limit_one_way_still_gets_its_advisory(tmp_path: Path) -> None:
    from argus_mask.models import Limits
    from argus_mask.turns import PoseScore, TurnReport

    store = GuidedStore(tmp_path / "assets")
    _seed_build(store)
    report = TurnReport(
        scores=(PoseScore(label="down", yaw=0, pitch=12, gap=0.9, region="crown"),),
        limits=Limits(pitch_down=8.0),
        threshold=DEFAULT_GAP,
    )

    async def run():  # noqa: ANN202
        jobs = TurnsJobs(store, TurnsSettings(script=None), analyze=lambda *_: report)
        job = jobs.start("guide", "c1")
        await asyncio.wait({job.task}, timeout=10)
        return job

    job = asyncio.run(run())
    assert (job.state, job.error) == ("done", None)
    (check,) = store.load("guide").get("turns", "c1").checks
    assert check.verdict == "advisory" and "yaw=none pitch_up=none" in check.reason


@pytest.mark.asyncio
async def test_asking_for_turns_hashes_nothing_on_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """start() runs on the loop: the head is hashed by the job, in a thread, where a changed one still fails it."""
    import threading

    from argus_mask.editor import turns

    store = GuidedStore(tmp_path / "assets")
    _seed_build(store)
    jobs = TurnsJobs(store, TurnsSettings(script=None), analyze=analyze_synthetic(weak=True))
    loop, on_loop = threading.get_ident(), []
    sha256_file = turns.sha256_file
    monkeypatch.setattr(
        turns, "sha256_file", lambda path: on_loop.append(threading.get_ident() == loop) or sha256_file(path)
    )
    store.path("guide", "candidates/c1/head.zip").write_bytes(b"another head")
    job = jobs.start("guide", "c1")
    await settle(job)
    assert on_loop and not any(on_loop)
    assert job.state == "failed" and "head changed" in job.error
    store.path("guide", "candidates/c1/head.zip").unlink()
    with pytest.raises(GuidedError, match="not where its build kept it"):
        jobs.start("guide", "c1")


async def test_a_head_changed_after_it_was_hashed_is_not_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The head changes between the job's hash and the copy it serves: the copy is checked, and nothing is measured."""
    from argus_mask.editor import scripts

    store = GuidedStore(tmp_path / "assets")
    _seed_build(store)
    script = tmp_path / "measure_turns.py"
    script.write_text("raise SystemExit('not run')\n", encoding="utf-8")
    jobs = TurnsJobs(store, TurnsSettings(script=script))
    measured: list[str] = []

    async def never(*_: object) -> dict:
        measured.append("ran")
        return {}

    monkeypatch.setattr(jobs, "_script", never)
    monkeypatch.setattr(scripts.shutil, "copyfile", lambda _src, dst: Path(dst).write_bytes(b"swapped head"))
    job = jobs.start("guide", "c1")
    await settle(job)
    assert job.state == "failed" and "head changed" in job.error
    assert measured == [] and store.load("guide").get("turns", "c1") is None


def test_a_turns_report_is_judged_at_the_configured_threshold() -> None:
    """The script was asked for one threshold: a report that says it measured at another, or does not say, is refused
    rather than judged against a threshold nobody asked for."""
    pose = {"label": "left", "yaw": 30, "pitch": 0, "gap": 0.2, "region": "temple"}
    raw = {"poses": [pose], "limits": {}}
    with pytest.raises(TurnsError, match="did not say"):
        report_from(raw, 0.25)
    assert report_from({**raw, "threshold": 0.25}, 0.25).threshold == 0.25
    with pytest.raises(TurnsError, match="threshold 0.18"):
        report_from({**raw, "threshold": 0.18}, 0.25)
    for said, configured in ((True, 1.0), (False, 0.0)):  # a bool is not a number the script measured at
        with pytest.raises(TurnsError, match=f"threshold {said!r}"):
            report_from({**raw, "threshold": said}, configured)


@pytest.mark.parametrize(
    ("bad", "expected"),
    [
        ({"limits": None}, "limits None"),
        ({"limits": [30, 20]}, r"limits \[30, 20\]"),
        ({"limits": {"yaw": 30, "roll": 5}}, "roll"),
        ({"limits": {"yaw": "far"}}, "yaw"),
        ({"poses": [{"label": "left", "yaw": 30}]}, "pitch"),
        ({"poses": [None]}, "TypeError"),
        ({"poses": [{"label": "left", "yaw": 30, "pitch": 0, "gap": float("nan"), "region": "temple"}]}, "finite"),
        ({"poses": [{"label": "left", "yaw": "inf", "pitch": 0, "gap": 0.1, "region": "temple"}]}, "finite"),
        ({"poses": [{"label": "up", "yaw": 0, "pitch": "-inf", "gap": 0.1, "region": "hairline"}]}, "finite"),
        ({"limits": {"yaw": float("nan")}}, "yaw"),
        ({"limits": {"jaw": float("inf")}}, "jaw"),
    ],
    ids=[
        "no-limits",
        "limits-a-list",
        "unknown-limit",
        "limit-not-a-number",
        "pose-missing-a-field",
        "pose-not-an-object",
        "gap-nan",  # never >= the threshold: it would pass the pose
        "yaw-inf",
        "pitch-minus-inf",
        "limit-nan",
        "limit-inf",
    ],
)
def test_turns_output_that_does_not_hold_up_is_refused_in_the_jobs_words(bad: dict, expected: str) -> None:
    """Malformed limits or poses are a TurnsError that says what to fix, never a raw KeyError or TypeError."""
    base = {
        "threshold": 0.25,
        "poses": [{"label": "left", "yaw": 30, "pitch": 0, "gap": 0.1, "region": "temple"}],
        "limits": {"yaw": 30, "pitch_up": 15, "pitch_down": 15},
    }
    assert report_from(base, 0.25).limits.yaw == 30
    with pytest.raises(TurnsError, match="measure_turns.py") as exc_info:
        report_from({**base, **bad}, 0.25)
    assert re.search(expected, str(exc_info.value)), f"{expected!r} not in {exc_info.value!r}"


def test_turns_output_missing_limits_is_refused() -> None:
    missing = {"threshold": 0.25, "poses": [{"label": "left", "yaw": 30, "pitch": 0, "gap": 0.1, "region": "temple"}]}
    with pytest.raises(TurnsError, match="limits None"):
        report_from(missing, 0.25)


@pytest.mark.asyncio
async def test_turns_measure_runs_manifest_and_json_io_off_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Manifest hashing/writing and reading turns.json run in worker threads, never on the event loop."""
    import json
    import threading

    from argus_mask.editor import turns as turns_mod
    from tests.helpers import make_splat_zip

    assets = tmp_path / "assets"
    store = GuidedStore(assets)
    store.create("guide")
    portrait = store.keep("guide", "portrait", "candidates/c1/portrait.png", b"p")
    store.put("guide", StepResult(step="source", candidate="c1", outputs=[portrait]))
    store.put("guide", StepResult(step="portrait", candidate="c1", checks=[Check(name="framing", verdict="passed")]))
    head_src = tmp_path / "head.zip"
    make_splat_zip(head_src, folder="head")
    head = store.keep("guide", "head", "candidates/c1/head.zip", head_src.read_bytes())
    store.put(
        "guide",
        StepResult(step="build", candidate="c1", checks=[Check(name="pipeline", verdict="passed")], outputs=[head]),
    )

    from types import SimpleNamespace

    loop_thread = threading.current_thread()
    seen_threads: dict[str, list[threading.Thread]] = {"build_manifest": [], "json_loads": []}
    real_build_manifest = turns_mod.build_manifest
    real_loads = turns_mod.json.loads

    def spy_build_manifest(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        seen_threads["build_manifest"].append(threading.current_thread())
        return real_build_manifest(*args, **kwargs)

    def spy_loads(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        seen_threads["json_loads"].append(threading.current_thread())
        return real_loads(*args, **kwargs)

    class StubServer:
        url = "http://127.0.0.1:0"

        def __init__(self, _root: Path) -> None:
            pass

        def start(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    async def fake_script(_job, _url: str, out: Path) -> dict:  # noqa: ANN001
        out.write_text(
            json.dumps(
                {
                    "threshold": DEFAULT_GAP,
                    "poses": [{"label": "front", "yaw": 0, "pitch": 0, "gap": 0.05, "region": "crown"}],
                    "limits": {"yaw": 20, "pitch_up": 10, "pitch_down": 10},
                }
            ),
            encoding="utf-8",
        )
        return {"seconds": 0.1}

    monkeypatch.setattr(turns_mod, "build_manifest", spy_build_manifest)
    monkeypatch.setattr(turns_mod, "json", SimpleNamespace(loads=spy_loads, JSONDecodeError=json.JSONDecodeError))
    monkeypatch.setattr(turns_mod, "HeadServer", StubServer)

    jobs = TurnsJobs(store, TurnsSettings(script=tmp_path / "fake.mjs"))
    monkeypatch.setattr(jobs, "_script", fake_script)
    monkeypatch.setattr(jobs, "check", lambda: None)

    job = jobs.start("guide", "c1")
    await settle(job)
    assert job.state == "done", job.error
    assert seen_threads["build_manifest"]
    assert all(t is not loop_thread for t in seen_threads["build_manifest"])
    assert seen_threads["json_loads"]
    assert all(t is not loop_thread for t in seen_threads["json_loads"])


@pytest.mark.asyncio
async def test_malformed_script_output_raises_turns_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import argus_mask.editor.turns as turns_mod
    from tests.helpers import make_splat_zip

    store = GuidedStore(tmp_path / "assets")
    store.create("guide")
    portrait = store.keep("guide", "portrait", "candidates/c1/portrait.png", b"p")
    store.put("guide", StepResult(step="source", candidate="c1", outputs=[portrait]))
    store.put("guide", StepResult(step="portrait", candidate="c1", checks=[Check(name="framing", verdict="passed")]))
    head_src = tmp_path / "head.zip"
    make_splat_zip(head_src, folder="head")
    head = store.keep("guide", "head", "candidates/c1/head.zip", head_src.read_bytes())
    store.put(
        "guide",
        StepResult(step="build", candidate="c1", checks=[Check(name="pipeline", verdict="passed")], outputs=[head]),
    )

    class StubServer:
        def __init__(self, _serve: Path) -> None:
            self.url = "http://127.0.0.1:0"

        def start(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    async def fake_script(_job, _url: str, out: Path) -> dict:
        out.write_text("{not valid json", encoding="utf-8")
        return {"seconds": 0.1}

    monkeypatch.setattr(turns_mod, "HeadServer", StubServer)
    jobs = TurnsJobs(store, TurnsSettings(script=tmp_path / "fake.mjs"))
    monkeypatch.setattr(jobs, "_script", fake_script)
    monkeypatch.setattr(jobs, "check", lambda: None)

    job = turns_mod.TurnsJob(id="malformed", build_id="guide", candidate="c1")
    with pytest.raises(TurnsError, match="could not be parsed"):
        await jobs._measure(job)
