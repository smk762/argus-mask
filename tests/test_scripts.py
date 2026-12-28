"""What the rest, turns and speech jobs share (``editor/scripts.py``): the script they run ends whole, and so does the
server they run it against."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from argus_mask.config import RestSettings, SpeechSettings, TurnsSettings
from argus_mask.editor import rest_fit, scripts, speech
from argus_mask.editor.guided import GuidedStore
from argus_mask.editor.rest_fit import RestError, RestFits
from argus_mask.editor.scripts import MEDIAPIPE
from argus_mask.editor.speech import SpeechError, SpeechJobs
from argus_mask.editor.turns import TurnsError, TurnsJobs

# uv, as a stand-in: it starts a child of its own (the browser's part) and waits, as uv does for the script.
UV = """#!/usr/bin/env bash
sleep 60 &
echo $! > "$FAKE/child"
echo $$ > "$FAKE/pid"
wait
"""


def _alive(pid: int) -> bool:
    """Running: not gone, not a zombie (Z), and not one being reaped at this moment (X)."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] not in "ZX"
    except OSError:
        return False


def _written(path: Path) -> bool:
    """The stand-in has written its whole number here (it ends each with a newline)."""
    return path.is_file() and path.read_text().endswith("\n")


def _run(kind: str, tmp_path: Path, timeout_s: float):  # noqa: ANN202 - a coroutine, and the error a timeout gives
    files = {n: tmp_path / n for n in ("script.py", "talk.json", "model.task", "portrait.png", "out.json", "uv")}
    for path in files.values():
        path.write_text("")
    files["uv"].write_text(UV)
    files["uv"].chmod(0o755)
    common = {"script": files["script.py"], "uv": str(files["uv"]), "timeout_s": timeout_s}
    store, job, url, out = GuidedStore(tmp_path), SimpleNamespace(id="j", candidate="c1"), "http://x", files["out.json"]
    if kind == "rest":
        jobs = RestFits(store, RestSettings(**common, landmarker=files["model.task"]))
        return jobs._script(job, url, files["portrait.png"], out), RestError
    if kind == "turns":
        return TurnsJobs(store, TurnsSettings(**common))._script(job, url, out), TurnsError
    settings = SpeechSettings(**common, take=files["talk.json"], landmarker=files["model.task"])
    return SpeechJobs(store, settings)._script(job, url, "face", out), SpeechError


@pytest.mark.parametrize("kind", ["rest", "speech"])
async def test_a_mediapipe_script_runs_on_a_python_that_has_its_wheel(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """uv gives a fresh checkout its newest Python, which the pinned MediaPipe has no wheel for, and no Playwright."""
    ran: list[list[str]] = []

    async def run(argv: list[str], **_: object) -> tuple[int, str]:
        ran.append(argv)
        return 0, ""

    module = {"rest": rest_fit, "speech": speech}[kind]
    monkeypatch.setattr(module, "run_script", run)
    coro, _ = _run(kind, tmp_path, 30)
    await coro
    flags = ran[0][1 : ran[0].index("python")]
    assert "--isolated" in flags, "the checkout's .venv would be rebuilt on another Python"
    assert flags[flags.index("--python") + 1] == "3.12"
    assert {w for f, w in itertools.pairwise(flags) if f == "--with"} >= {MEDIAPIPE, "playwright", "pillow"}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
@pytest.mark.parametrize("ended", ["stopped", "timed out"])
@pytest.mark.parametrize("kind", ["rest", "turns", "speech"])
async def test_a_script_ends_with_everything_it_started(
    kind: str, ended: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE", str(tmp_path))
    coro, error = _run(kind, tmp_path, 0.5 if ended == "timed out" else 30)
    try:
        if ended == "timed out":
            with pytest.raises(error, match="took more than"):
                await asyncio.wait_for(coro, 10)  # it does not wait for what it left running
        else:
            task = asyncio.create_task(coro)
            deadline = time.monotonic() + 10
            while not all(_written(tmp_path / n) for n in ("child", "pid")) and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            task.cancel()
            done, _ = await asyncio.wait({task}, timeout=10)
            assert done and task.cancelled()
        pids = [int((tmp_path / n).read_text()) for n in ("child", "pid")]
        for _ in range(100):  # a killed child is init's to reap
            if not any(map(_alive, pids)):
                break
            await asyncio.sleep(0.02)
        assert not any(map(_alive, pids))
    finally:
        # Whatever it started, even if the test stopped before reading both. Only what still runs: a pid found gone
        # may be another process's by now.
        for name in ("child", "pid"):
            if _written(tmp_path / name) and _alive(pid := int((tmp_path / name).read_text())):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, 9)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
async def test_a_second_cancel_during_cleanup_still_kills_the_process_group(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    killed: list[int] = []

    class Process:
        pid = 1234

        async def wait(self) -> None:
            return

    async def start_process(*_: object, **__: object) -> Process:
        started.set()
        await release.wait()
        return Process()

    monkeypatch.setattr(scripts.asyncio, "create_subprocess_exec", start_process)
    monkeypatch.setattr(scripts.os, "killpg", lambda pid, signal: killed.append(pid))
    task = asyncio.create_task(scripts.run_script(["script"], cwd=tmp_path, timeout_s=30, env={}))
    await started.wait()
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert killed == [1234]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
async def test_a_script_cancelled_while_it_starts_ends_with_everything_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The script runs before asyncio hands its process over. Cancelled in between, asyncio kills that process alone."""
    monkeypatch.setenv("FAKE", str(tmp_path))
    popen = subprocess.Popen
    coro, _ = _run("rest", tmp_path, 30)
    task = asyncio.create_task(coro)

    def started(*args: object, **kwargs: object) -> subprocess.Popen:
        proc = popen(*args, **kwargs)
        deadline = time.monotonic() + 10
        while not all(_written(tmp_path / n) for n in ("child", "pid")) and time.monotonic() < deadline:
            time.sleep(0.01)
        task.cancel()
        return proc

    monkeypatch.setattr(subprocess, "Popen", started)
    try:
        done, _ = await asyncio.wait({task}, timeout=20)
        assert done and task.cancelled()
        pids = [int((tmp_path / n).read_text()) for n in ("child", "pid")]
        for _ in range(100):
            if not any(map(_alive, pids)):
                break
            await asyncio.sleep(0.02)
        assert not any(map(_alive, pids))
    finally:
        for name in ("child", "pid"):
            if _written(tmp_path / name) and _alive(pid := int((tmp_path / name).read_text())):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, 9)


def test_a_server_that_does_not_come_up_in_time_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from argus_mask.editor import scripts  # noqa: PLC0415

    monkeypatch.setattr(scripts, "START_S", 0.2)
    server = scripts.HeadServer(tmp_path)

    async def never_up(sockets=None) -> None:  # a server whose startup hangs until it is told to exit
        while not server.server.should_exit:
            await asyncio.sleep(0.01)

    # Not START_S = 0 alone: a fast runner's server could be up before the first look, and start() rightly says so.
    server.server.startup = never_up
    assert server.start() is False
    assert server.server.should_exit
    server.thread.join(10)
    assert not server.thread.is_alive()


def test_a_server_stopped_before_it_started_never_serves(tmp_path: Path) -> None:
    """A job cancelled while its server's start waits for a thread: the start that comes later does nothing."""
    from argus_mask.editor.scripts import HeadServer  # noqa: PLC0415

    server = HeadServer(tmp_path)
    server.stop()
    assert server.start() is False and not server.thread.is_alive()


def test_a_server_serves_and_stops(tmp_path: Path) -> None:
    from urllib.request import urlopen  # noqa: PLC0415

    from argus_mask.editor.scripts import HeadServer  # noqa: PLC0415

    server = HeadServer(tmp_path)
    try:
        assert server.start() is True
        with urlopen(f"{server.url}/health", timeout=5) as reply:  # noqa: S310
            assert reply.status == 200
    finally:
        server.stop()
    assert not server.thread.is_alive()


def test_a_head_that_does_not_match_is_never_left_where_it_is_served(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """The copy is checked before it is served: a mismatch leaves what was at the serving path, and no stray copy."""
    import hashlib  # noqa: PLC0415

    from argus_mask.editor import scripts  # noqa: PLC0415
    from argus_mask.editor.guided import Artifact, GuidedError  # noqa: PLC0415

    head = tmp_path / "head.zip"
    head.write_bytes(b"the recorded head")
    recorded = Artifact(name="head", sha256=hashlib.sha256(b"the recorded head").hexdigest())
    model = tmp_path / "serve" / "face.zip"
    model.parent.mkdir()
    model.write_bytes(b"what was served before")
    monkeypatch.setattr(scripts.shutil, "copyfile", lambda _src, dst: Path(dst).write_bytes(b"swapped head"))
    with pytest.raises(GuidedError, match="head changed"):
        scripts.copy_head(recorded, head, model, "c1")
    assert model.read_bytes() == b"what was served before"
    assert sorted(p.name for p in model.parent.iterdir()) == ["face.zip"]
    monkeypatch.undo()
    scripts.copy_head(recorded, head, model, "c1")
    assert model.read_bytes() == b"the recorded head" and sorted(p.name for p in model.parent.iterdir()) == ["face.zip"]


def test_two_jobs_copying_the_same_head_never_share_a_copy(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """A second job copies the same candidate's head while the first is checking its copy: each checks and renames
    its own, so neither fails on the other's and what is served is a head that was checked."""
    import hashlib  # noqa: PLC0415

    from argus_mask.editor import scripts  # noqa: PLC0415
    from argus_mask.editor.guided import Artifact  # noqa: PLC0415

    first, second = tmp_path / "first.zip", tmp_path / "second.zip"
    first.write_bytes(b"the first head")
    second.write_bytes(b"the second head")
    model = tmp_path / "serve" / "face.zip"
    model.parent.mkdir()
    real = scripts.sha256_file
    nested: list[bool] = []

    def checks_while_another_copies(path: Path) -> str:
        if not nested:  # the first job is checking its copy: the second runs whole meanwhile
            nested.append(True)
            scripts.copy_head(Artifact(name="head", sha256=real(second)), second, model, "c1")
        return real(path)

    monkeypatch.setattr(scripts, "sha256_file", checks_while_another_copies)
    scripts.copy_head(Artifact(name="head", sha256=hashlib.sha256(b"the first head").hexdigest()), first, model, "c1")
    assert model.read_bytes() == b"the first head"
    assert sorted(p.name for p in model.parent.iterdir()) == ["face.zip"]
