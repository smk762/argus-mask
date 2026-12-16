"""The argus-iris broker wiring (#125): the committed tenant manifest, and the leases mask takes for others' GPUs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from pathlib import Path

import pytest
from argus_cortex.gpu import GpuLeaseRefused, NullCoordinator
from argus_cortex.gpu_wire import load_tenant_manifest
from starlette.testclient import TestClient

from argus_mask import gpu
from argus_mask.config import EditorSettings, Settings
from argus_mask.editor.app import create_editor_app
from argus_mask.server.app import create_app
from tests.helpers import fake_a2f, fake_tts, make_face, tone, write_wav

MANIFEST = Path(__file__).resolve().parent.parent / "gpu-tenant.yaml"
HELLO = json.dumps({"sample_rate": 16000, "format": "f32le"})


class Recording:
    """A coordinator that records each lease: its options when asked, and when it is released."""

    name = "rec"

    def __init__(self, *, block: bool = False, refuse: bool = False) -> None:
        self.events: list[tuple[str, dict]] = []
        self.block, self.refuse = block, refuse

    @contextlib.asynccontextmanager
    async def alease(self, *, caller: str, min_vram_mb: int, **options):
        self.events.append(("ask", {"caller": caller, "min_vram_mb": min_vram_mb, **options}))
        if self.refuse:
            raise GpuLeaseRefused("no room")
        granted = False
        try:
            if self.block:
                await asyncio.Event().wait()  # queued for ever
            self.events.append(("granted", {}))
            granted = True
            yield
        finally:
            # This lease, not an earlier one: a later give-up must not read as released because one was granted.
            self.events.append(("released" if granted else "gave up", {}))

    @property
    def kinds(self) -> list[str]:
        return [o["kind"] for e, o in self.events if e == "ask"]


def test_the_manifest_validates_and_agrees_with_the_leases_mask_takes() -> None:
    manifest = load_tenant_manifest(MANIFEST)
    assert manifest.tenant == "argus-mask"
    for kind, options in gpu.LEASES.items():
        declared = manifest.kind_for(kind)
        assert declared is not None, kind
        assert (declared.target, declared.vram_mb, declared.model_mb) == (
            options["target"],
            options["min_vram_mb"],
            options["model_mb"],
        )
        assert (declared.priority, declared.preemptible) == (options["priority"], options["preemptible"])
    assert manifest.kind_for(gpu.A2F_LIVE).priority == "realtime"
    assert [r.name for r in manifest.residents if r.pinned] == ["a2f"]


async def test_a_held_lease_never_delays_the_work_and_is_released_after_it() -> None:
    rec = Recording()
    async with gpu.hold(rec, gpu.A2F_LIVE, "t"):
        await asyncio.sleep(0)
        assert [e for e, _ in rec.events] == ["ask", "granted"]
    assert [e for e, _ in rec.events] == ["ask", "granted", "released"]

    queued = Recording(block=True)
    started = time.monotonic()
    async with gpu.hold(queued, gpu.A2F_LIVE, "t"):
        await asyncio.sleep(0.01)  # the work runs while the lease is still queued
    assert time.monotonic() - started < 1.0
    assert [e for e, _ in queued.events] == ["ask", "gave up"]  # the request is given up, not left queued

    refused = Recording(refuse=True)
    async with gpu.hold(refused, gpu.A2F_LIVE, "t"):  # a broker error is logged, never raised
        await asyncio.sleep(0.01)


async def test_cancelling_the_work_still_cancels_it() -> None:
    async def work() -> None:
        async with gpu.hold(Recording(), gpu.A2F_LIVE, "t"):
            await asyncio.sleep(10)

    task = asyncio.create_task(work())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_later_abandoned_lease_is_a_give_up_after_one_was_granted() -> None:
    """A give-up is this lease, not any grant still in the log: a later one cancelled while queued is not released."""
    rec = Recording()
    async with rec.alease(caller="first", min_vram_mb=1):
        pass
    rec.block = True
    entered = asyncio.create_task(rec.alease(caller="second", min_vram_mb=1).__aenter__())
    await asyncio.sleep(0)
    entered.cancel()
    with pytest.raises(asyncio.CancelledError):
        await entered
    assert [e for e, _ in rec.events] == ["ask", "granted", "released", "ask", "gave up"]


def test_the_live_lease_goes_only_to_the_broker_with_no_fallback(monkeypatch) -> None:
    monkeypatch.delenv("ARGUS_GPU_COORDINATOR", raising=False)
    assert isinstance(gpu.live_coordinator(), NullCoordinator)
    monkeypatch.setenv("ARGUS_GPU_COORDINATOR", "lease")  # the host-wide lock: never for a broadcast
    assert isinstance(gpu.live_coordinator(), NullCoordinator)
    monkeypatch.setenv("ARGUS_GPU_COORDINATOR", "broker")
    monkeypatch.setenv("ARGUS_GPU_BROKER_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ARGUS_GPU_TENANT_MANIFEST", str(MANIFEST))
    monkeypatch.setenv("ARGUS_GPU_BROKER_FALLBACK", "lease")
    live = gpu.live_coordinator()
    assert live.name == "broker" and isinstance(live.fallback, NullCoordinator)
    assert live.tenant == "argus-mask"
    assert gpu.coordinator().fallback.name == "lease"  # voice making falls back as any job does


def test_a_broker_url_alone_selects_the_broker_and_finds_the_manifest(monkeypatch) -> None:
    """cortex 0.15: the URL is enough, and ./gpu-tenant.yaml (/app in the image) is the manifest."""
    monkeypatch.chdir(MANIFEST.parent)
    monkeypatch.setenv("ARGUS_GPU_BROKER_URL", "http://127.0.0.1:9")
    live = gpu.live_coordinator()
    assert live.name == "broker" and isinstance(live.fallback, NullCoordinator)
    assert live.manifest is not None and live.manifest.tenant == "argus-mask"
    monkeypatch.setenv("ARGUS_GPU_COORDINATOR", "none")  # an explicit coordinator still wins
    assert isinstance(gpu.live_coordinator(), NullCoordinator)


def test_the_a2f_resident_names_no_host() -> None:
    """The broker places a2f by its container and the node it runs on, never a host the manifest names."""
    (a2f,) = load_tenant_manifest(MANIFEST).residents
    assert (a2f.name, a2f.container, a2f.base_url) == ("a2f", "a2f", None)


@pytest.fixture
def broker(monkeypatch):
    """Point live_coordinator() at an in-memory broker; return the requests it saw."""
    httpx = pytest.importorskip("httpx")
    seen: list = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200 if request.method == "POST" else 204, json={})

    real = gpu.live_coordinator

    def with_transport():
        coord = real()
        if coord.name == "broker":
            coord._async_transport = httpx.MockTransport(handler)
        return coord

    monkeypatch.setattr("argus_mask.server.app.live_coordinator", with_transport)
    monkeypatch.chdir(MANIFEST.parent)  # ./gpu-tenant.yaml, as /app/gpu-tenant.yaml is in the image
    return seen


def test_the_server_registers_at_startup_and_signs_off(broker, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ARGUS_GPU_BROKER_URL", "https://broker.invalid:8120")  # cortex sends no token over plain http
    monkeypatch.setenv("ARGUS_GPU_BROKER_TOKEN", "caller-secret")
    with TestClient(create_app(Settings(assets_dir=tmp_path))):
        end = time.monotonic() + 5
        while not broker and time.monotonic() < end:
            time.sleep(0.01)
        assert broker, "no registration at startup"
        post = broker[0]
        assert (post.method, post.url.path) == ("POST", "/tenants")
        assert post.headers["authorization"] == "Bearer caller-secret"
        body = json.loads(post.content)
        assert body["tenant"] == "argus-mask"
        assert [r["name"] for r in body["residents"]] == ["a2f"]
    assert (broker[-1].method, broker[-1].url.path) == ("DELETE", "/tenants/argus-mask")


def test_the_server_registers_nothing_without_a_broker_url(broker, tmp_path) -> None:
    with TestClient(create_app(Settings(assets_dir=tmp_path))) as client:
        assert client.get("/health").status_code == 200
        time.sleep(0.05)
    assert broker == []


def test_a_live_a2f_stream_holds_a_realtime_lease_for_its_length(tmp_path) -> None:
    make_face(tmp_path)
    rec = Recording()
    with fake_a2f() as url:
        app = create_app(Settings(assets_dir=tmp_path, driver="a2f", a2f_url=url), gpu=rec)
        with TestClient(app) as client, client.websocket_connect("/session/test-head/source") as source:
            source.send_text(HELLO)
            assert source.receive_json()["type"] == "ready"
            source.send_bytes(tone(0.5, 16000).astype("<f4").tobytes())
            # send_bytes returns once the bytes are queued. Wait until the server has the lease, and
            # check it is still held, before ending the stream.
            deadline = time.monotonic() + 2
            while [e for e, _ in rec.events] != ["ask", "granted"] and time.monotonic() < deadline:
                time.sleep(0.01)
            assert [e for e, _ in rec.events] == ["ask", "granted"]  # held while the stream runs
            assert rec.events[-1][0] == "granted"
            source.send_text(json.dumps({"type": "end"}))
            assert source.receive_json()["type"] == "done"
    asked = rec.events[0][1]
    assert (asked["kind"], asked["priority"], asked["preemptible"]) == ("a2f-live", "realtime", False)
    assert asked["caller"] == "argus-mask:test-head"
    assert rec.events[-1][0] == "released"


def test_the_energy_driver_takes_no_lease(tmp_path) -> None:
    make_face(tmp_path)
    rec = Recording()
    wav = write_wav(tmp_path / "a.wav", tone(0.3))
    with TestClient(create_app(Settings(assets_dir=tmp_path), gpu=rec)) as client:
        assert client.post("/push?face=test-head", content=wav.read_bytes()).status_code == 200
    assert rec.events == []


def test_making_a_voice_waits_for_a_voice_make_lease(tmp_path) -> None:
    from tests.test_voices_page import speechlike  # noqa: PLC0415

    script = "Good morning. I keep an eye on the systems, and I read out what matters."
    ed = EditorSettings(voices_dir=tmp_path / "voices", recordings_dir=tmp_path / "rec")
    for coordinator, state in ((Recording(), "done"), (Recording(refuse=True), "failed")):
        with (
            fake_tts(speechlike(3.0, 24000), 24000) as (tts, seen),
            TestClient(
                create_editor_app(Settings(assets_dir=tmp_path / "assets", tts_url=tts), ed, gpu=coordinator)
            ) as c,
        ):
            job = c.post("/voice/generate", json={"script": script}).json()
            end = time.monotonic() + 10
            while job["state"] == "running" and time.monotonic() < end:
                time.sleep(0.05)
                job = c.get(f"/voice/generate/{job['id']}").json()
            assert job["state"] == state, job
            assert coordinator.kinds == ["voice-make"]
            if state == "failed":
                assert "no room" in job["error"] and not seen  # the service was never asked
