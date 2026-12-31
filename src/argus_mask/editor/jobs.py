"""Shared bookkeeping for the editor's guided jobs: keep, launch, run, stop.

Each step still decides when a job may start and how it measures. The start, stop and settle code was copied
across the job managers; this is the one copy.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, MutableMapping
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol

import structlog

from argus_mask.editor.guided import GuidedError, StepResult

log = structlog.get_logger(__name__)

JOBS_KEEP = 20


class LiveJob(Protocol):
    id: str
    state: str
    stage: str
    ended: float | None
    task: asyncio.Task | None

    @property
    def live(self) -> bool: ...


class StepJob(LiveJob, Protocol):
    """A job that scores one candidate and puts what it found into its build's record."""

    build_id: str
    candidate: str
    status: str | None
    error: str | None


def uv_missing(uv: str) -> str | None:
    """Why a step whose ``lam/`` script runs through *uv* cannot run, or None: asked before a job starts, so the page
    says it instead of a job failing on it."""
    if shutil.which(uv) is not None:
        return None
    return (
        f"uv not found: {uv!r} (set ARGUS_MASK_UV to its full path: a service's PATH can be shorter than your shell's)"
    )


def remember[J: LiveJob](jobs: MutableMapping[str, J], job: J) -> None:
    """Keep *job*, dropping the oldest finished ones past :data:`JOBS_KEEP`."""
    jobs.pop(job.id, None)
    jobs[job.id] = job
    finished = [old for old in jobs.values() if not old.live]
    for old in finished[:-JOBS_KEEP]:
        jobs.pop(old.id, None)


def launch(job: LiveJob, run: Coroutine[Any, Any, None]) -> None:
    """Start *run* as *job*'s task. A cancelled run that catches nothing must not stay live, which would refuse the
    candidate for good: it reads as stopped. An unexpected exception is logged and marks the job failed."""

    def settled(task: asyncio.Task) -> None:
        exc = None if task.cancelled() else task.exception()
        if exc is not None:
            reason = f"{type(exc).__name__}: {exc}"
            log.warning("job_crashed", job=job.id, reason=reason)
            if job.live:
                job.state, job.stage = "failed", "failed"
            if hasattr(job, "error") and not job.error:
                job.error = reason
        elif job.live:
            job.state, job.stage = "stopped", "stopped"
        job.ended = job.ended or time.monotonic()

    job.task = asyncio.create_task(run)
    job.task.add_done_callback(settled)


async def run_step(
    job: StepJob,
    *,
    name: str,
    stage: str,
    turn: AbstractAsyncContextManager,
    measure: Callable[[], Awaitable[StepResult]],
    took: Callable[[StepResult], None] = lambda _: None,
    done: tuple[str, ...] = ("passed", "advisory"),
) -> None:
    """Wait for *turn*, then run *measure*, which returns the result as the record kept it. *took* copies what the
    page shows from it onto the job; a standing in *done* ends the job as done, any other as failed, saying why."""
    try:
        async with turn:
            job.state, job.stage = "running", stage
            kept = await measure()
        job.status = kept.standing
        took(kept)
        if kept.standing in done:
            job.state, job.stage = "done", "done"
        else:
            job.state, job.stage = "failed", kept.standing
            job.error = kept.named("failed", "refused", "not_checked")
    except asyncio.CancelledError:
        job.state, job.stage = "stopped", "stopped"
        raise
    except GuidedError as exc:
        job.state, job.stage, job.error = "failed", "failed", str(exc)
    except Exception as exc:  # noqa: BLE001 - the page must hear of it
        job.state, job.stage, job.error = "failed", "failed", f"{type(exc).__name__}: {exc}"
        log.warning(f"{name}_failed", build=job.build_id, candidate=job.candidate, reason=str(exc))
    finally:
        job.ended = time.monotonic()
    log.info(name, build=job.build_id, candidate=job.candidate, state=job.state)


async def stop_job[J: LiveJob](jobs: Mapping[str, J], job_id: str) -> J | None:
    """Cancel one live job and wait for it to finish. An unknown id returns ``None``."""
    job = jobs.get(job_id)
    if job is not None and job.task is not None and not job.task.done():
        job.task.cancel()
        await asyncio.gather(job.task, return_exceptions=True)
    return job


async def stop_all_jobs(jobs: Mapping[str, LiveJob]) -> None:
    """Cancel every live job and wait for them to finish."""
    tasks = [job.task for job in jobs.values() if job.task is not None and not job.task.done()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
