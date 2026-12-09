"""GPU leases for work mask asks of others (#125): it runs none itself.

Mask's own process uses no GPU. Two services it drives do, and argus-iris (the suite's GPU broker) is told about
them through cortex's lease client, under the kinds in ``gpu-tenant.yaml``:

- ``a2f-live``: the Audio2Face server while a source is live on a face. ``realtime``, never preempted. Held in
  the background (:func:`hold`): asked for when the stream starts, released when it ends, and never waited on, so
  a slow or absent broker can never delay a mouth. Only the broker is asked: when it can't be reached there is no
  fallback, because the local lease is a host-wide lock and a broadcast would hold it for hours.
- ``voice-make``: a TTS service (Miso) making a voice, a candidate or a clone. ``interactive``; waited for, with
  ``ARGUS_GPU_BROKER_FALLBACK`` when the broker can't be reached, like any other job.
- ``lam-head``: building LAM splat heads (``lam/``, #155). ``batch``; waited for. Not preemptible: a head
  interrupted mid-build is lost. Taken by the editor's build job (``editor/lam_build.py``) only while the
  pipeline runs. Never held while argus-darkroom makes the portraits: darkroom leases for itself, and a lease
  held around it starves it.

Nothing here runs without a broker: ``ARGUS_GPU_BROKER_URL`` (and ``ARGUS_GPU_BROKER_TOKEN``) selects it, as cortex
reads them, and ``ARGUS_GPU_COORDINATOR`` (``none`` by default without a URL) can name another; see ``.env.example``.
The server registers ``gpu-tenant.yaml`` with the broker at startup (:func:`registered`), so the broker knows the
Audio2Face resident before the first stream. The editor never registers: its shutdown would sign the server off.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import structlog

log = structlog.get_logger()

A2F_LIVE = "a2f-live"
VOICE_MAKE = "voice-make"
LAM_HEAD = "lam-head"
# What each kind asks for: gpu-tenant.yaml declares the same (tests/test_gpu_tenant.py checks they agree).
A2F_VRAM_MB = 500  # the Audio2Face worker, measured on a 3090: its model stays loaded
VOICE_VRAM_MB = 2500  # Miso with its model loaded (2.3 GB on a 3090), and room to synthesise
LAM_VRAM_MB = 10000  # LAM peaks near 9 GB on a 3090
LEASES: dict[str, dict[str, Any]] = {
    A2F_LIVE: {
        "kind": A2F_LIVE,
        "target": "a2f",
        "min_vram_mb": A2F_VRAM_MB,
        "model_mb": A2F_VRAM_MB,
        "priority": "realtime",
        "preemptible": False,
    },
    VOICE_MAKE: {
        "kind": VOICE_MAKE,
        "target": "miso",
        "min_vram_mb": VOICE_VRAM_MB,
        "model_mb": 2300,
        "priority": "interactive",
        "preemptible": False,
    },
    LAM_HEAD: {
        "kind": LAM_HEAD,
        "target": "in-process",
        "min_vram_mb": LAM_VRAM_MB,
        "model_mb": 0,
        "priority": "batch",
        "preemptible": False,
    },
}
RELEASE_WAIT_S = 5.0  # a granted lease's release, at the end of a stream; past this it is cancelled


def coordinator() -> Any:  # noqa: ANN401 - a cortex GpuCoordinator; cortex.gpu needs no extra to import
    """The coordinator the environment names, as every suite service reads it."""
    from argus_cortex.gpu import coordinator_from_env  # noqa: PLC0415

    return coordinator_from_env()


def _skipped_suite_line(name: str) -> str | None:
    """Where the suite file sets *name* on a line cortex skipped as unparseable (``<file>:<line>``), if it does."""
    from argus_cortex import settings  # noqa: PLC0415

    path = settings.suite_file()
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):  # cortex reports an unreadable file itself
        return None
    _, bad = settings.parse_env(text)
    lines = text.splitlines()
    for number in bad:
        line = lines[number - 1].strip().removeprefix("export ").lstrip()
        if line.partition("=")[0].strip() == name:
            return f"{path}:{number}"
    return None


def live_coordinator() -> Any:  # noqa: ANN401
    """The broker, with no fallback, when the environment selects it as cortex does (``ARGUS_GPU_BROKER_URL`` with
    ``ARGUS_GPU_COORDINATOR`` unset, or ``ARGUS_GPU_COORDINATOR=broker``); otherwise one that does nothing."""
    from argus_cortex import settings  # noqa: PLC0415
    from argus_cortex.gpu import NullCoordinator, build_coordinator  # noqa: PLC0415

    def env(name: str) -> str:
        # The environment, then the suite file (cortex's settings), as coordinator_from_env reads them.
        return settings.get(name) or ""

    url = env("ARGUS_GPU_BROKER_URL") or None
    if (env("ARGUS_GPU_COORDINATOR").lower() or ("broker" if url else "none")) != "broker":
        return NullCoordinator()
    if settings.source("ARGUS_GPU_BROKER_TOKEN") != "env" and (where := _skipped_suite_line("ARGUS_GPU_BROKER_TOKEN")):
        # Cortex only warns about a line it cannot parse, and sets the name to the line's whole value text, quotes
        # included: mask would send the broker a token that is not the one meant and learn it at the first lease.
        # Refused here, where the operator is looking.
        from argus_mask.config import ConfigError  # noqa: PLC0415

        raise ConfigError(
            f"ARGUS_GPU_BROKER_TOKEN is set at {where} but that line does not parse (an unclosed quote?), so the "
            "broker would not be sent the token meant: fix the line, or set ARGUS_GPU_BROKER_TOKEN in the environment"
        )
    # find_tenant_manifest is only on newer cortex; import it only on the broker path.
    from argus_cortex.gpu import find_tenant_manifest  # noqa: PLC0415

    return build_coordinator(
        "broker",
        broker_url=url,
        broker_token=env("ARGUS_GPU_BROKER_TOKEN") or None,
        tenant=env("ARGUS_GPU_TENANT") or None,
        manifest_path=env("ARGUS_GPU_TENANT_MANIFEST") or find_tenant_manifest(),
        fallback="none",
    )


@contextlib.asynccontextmanager
async def registered(gpu: Any) -> AsyncIterator[None]:  # noqa: ANN401
    """Keep mask's tenant registered with the broker for the block (cortex's ``gpu.aregistered``): at once, again
    every few minutes, and signed off at the end. Nothing for a coordinator that is not the broker, and never
    blocking or raising on the broker's account, so the server starts whether or not iris is up."""
    from argus_cortex.gpu import aregistered  # noqa: PLC0415

    async with aregistered(gpu):
        yield


@contextlib.asynccontextmanager
async def hold(gpu: Any, kind: str, caller: str) -> AsyncIterator[None]:  # noqa: ANN401
    """Ask *gpu* for a lease of *kind* while the block runs, without waiting for it.

    The block starts at once. If the lease is granted it is released when the block ends (waiting up to
    ``RELEASE_WAIT_S``); if it is still queued then, the request is given up. A broker error is logged, never
    raised: the lease tells the broker what is running, and the work does not depend on it.
    """
    done = asyncio.Event()
    granted = asyncio.Event()

    async def run() -> None:
        try:
            async with gpu.alease(caller=caller, **LEASES[kind]):
                granted.set()
                await done.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - BrokerError, a refusal, an unreachable broker with no fallback
            log.warning("gpu_lease_failed", kind=kind, caller=caller, error=str(exc))

    task = asyncio.create_task(run())
    try:
        yield
    finally:
        done.set()
        if not granted.is_set():
            task.cancel()
        try:
            await asyncio.wait_for(task, RELEASE_WAIT_S)
        except (asyncio.CancelledError, TimeoutError):
            if not task.done():
                task.cancel()
            if asyncio.current_task() is not None and asyncio.current_task().cancelling():  # type: ignore[union-attr]
                raise


@contextlib.asynccontextmanager
async def lease(gpu: Any, kind: str, caller: str) -> AsyncIterator[None]:  # noqa: ANN401
    """Wait for a lease of *kind* and hold it while the block runs (``GpuLeaseTimeout``/``Refused`` if not had)."""
    async with gpu.alease(caller=caller, **LEASES[kind]):
        yield
