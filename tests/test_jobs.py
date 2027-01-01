"""The guided jobs' shared start, run and stop (editor/jobs.py)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from argus_mask.config import RestSettings, SpeechSettings, TurnsSettings
from argus_mask.editor.guided import GuidedError
from argus_mask.editor.jobs import JOBS_KEEP, launch, remember, run_step, stop_all_jobs, stop_job
from argus_mask.editor.rest_fit import RestFits
from argus_mask.editor.speech import SpeechJobs
from argus_mask.editor.turns import TurnsJobs


@dataclass
class Job:
    id: str = "a"
    build_id: str = "b"
    candidate: str = "c"
    state: str = "queued"
    stage: str = "waiting"
    status: str | None = None
    error: str | None = None
    ended: float | None = None
    task: asyncio.Task | None = None

    @property
    def live(self) -> bool:
        return self.state in ("queued", "running")


def _kept(standing: str) -> SimpleNamespace:
    return SimpleNamespace(standing=standing, named=lambda *_: "why")


def _run(job: Job, found, **options) -> None:
    async def measure():
        if isinstance(found, Exception):
            raise found
        return _kept(found)

    asyncio.run(run_step(job, name="x", stage="measuring", turn=asyncio.Lock(), measure=measure, **options))


def test_only_the_oldest_finished_jobs_are_dropped() -> None:
    jobs = {"live": Job("live", state="running")}
    for n in range(JOBS_KEEP + 3):
        remember(jobs, Job(f"j{n}", state="done"))
    assert "live" in jobs
    assert [i for i in jobs if i != "live"] == [f"j{n}" for n in range(3, JOBS_KEEP + 3)]


def test_re_remembering_existing_job_refreshes_eviction_order() -> None:
    jobs: dict[str, Job] = {}
    first = Job("first", state="running")
    remember(jobs, first)
    for n in range(JOBS_KEEP):
        remember(jobs, Job(f"j{n}", state="done"))
    first.state = "done"
    remember(jobs, first)
    assert "first" in jobs
    assert "j0" not in jobs


@pytest.mark.parametrize(
    ("found", "options", "ends"),
    [
        ("passed", {}, ("done", "done", "passed", None)),
        ("advisory", {}, ("done", "done", "advisory", None)),
        ("advisory", {"done": ("passed",)}, ("failed", "advisory", "advisory", "why")),
        ("refused", {}, ("failed", "refused", "refused", "why")),
        (GuidedError("no head"), {}, ("failed", "failed", None, "no head")),
        (OSError("disk"), {}, ("failed", "failed", None, "OSError: disk")),
    ],
)
def test_a_step_ends_as_its_result_stands(found, options, ends) -> None:
    job = Job()
    _run(job, found, **options)
    assert (job.state, job.stage, job.status, job.error) == ends
    assert job.ended is not None


def test_a_stopped_job_never_stays_live() -> None:
    async def go() -> None:
        jobs = {i: Job(i) for i in ("a", "b", "c")}
        for job in jobs.values():
            launch(job, asyncio.sleep(60))
        # Stopped before its task ever ran, so nothing in it could catch the cancel.
        assert await stop_job(jobs, "a") is jobs["a"]
        assert not jobs["a"].live
        assert jobs["b"].live
        await stop_all_jobs(jobs)
        assert [j.state for j in jobs.values()] == ["stopped"] * 3
        assert await stop_job(jobs, "nobody") is None

    asyncio.run(go())


def test_a_crashed_job_is_marked_failed_and_its_exception_is_retrieved() -> None:
    """An unhandled exception in a launched task must mark the job failed and retrieve the exception."""
    unhandled: list[dict] = []

    async def boom() -> None:
        raise RuntimeError("boom")

    async def go() -> Job:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, ctx: unhandled.append(ctx))
        job = Job("crash", state="running")
        launch(job, boom())
        assert job.task is not None
        # Wait without gather/result/exception: those retrieve the exception and
        # would let this pass even if launch() never read it. The extra sleep
        # lets the done callback run before the task is dropped.
        while not job.task.done():
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        # Drop the task reference and force GC so any unretrieved exception fires the loop's handler.
        job.task = None
        import gc

        gc.collect()
        return job

    job = asyncio.run(go())
    assert (job.state, job.stage, job.error) == ("failed", "failed", "RuntimeError: boom")
    assert job.ended is not None
    assert unhandled == []


@pytest.mark.parametrize("step", ["rest", "turns", "speech"])
def test_a_step_that_runs_through_uv_is_not_ready_without_it(tmp_path, step: str) -> None:
    """Turns and Speech once read as ready on a service whose PATH had no uv, and failed when run."""
    here = tmp_path / "file"
    here.write_text("#!/bin/sh\n")
    here.chmod(0o755)

    def reason(uv: str) -> str | None:
        jobs = {
            "rest": lambda: RestFits(None, RestSettings(script=here, landmarker=here, uv=uv)),
            "turns": lambda: TurnsJobs(None, TurnsSettings(script=here, uv=uv)),
            "speech": lambda: SpeechJobs(None, SpeechSettings(script=here, take=here, landmarker=here, uv=uv)),
        }[step]()
        state = jobs.state()
        assert state["ready"] is (state["reason"] is None)
        return state["reason"]

    assert reason(str(here)) is None
    assert "ARGUS_MASK_UV" in reason(str(tmp_path / "no-uv"))
