"""a2f/server.py's GET /health body: argus-cortex's ServiceHealth, with the fields its readers already use.

The a2f image has no argus-cortex, so the server builds the body by hand; this checks it with cortex's own model,
so the two cannot drift. Loaded by path: a2f/ is not a package. Importing it needs only the standard library and
websockets (no CUDA, no worker).
"""

from __future__ import annotations

import asyncio
import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest
from argus_cortex.peers import PEER_NAME_PATTERN
from argus_cortex.service import SERVICE_VERSION, ServiceHealth
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from argus_mask.drivers.a2f import A2FDriver
from tests.helpers import live_server

_SPEC = importlib.util.spec_from_file_location("a2f_server", Path(__file__).parent.parent / "a2f" / "server.py")
assert _SPEC is not None and _SPEC.loader is not None
server = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(server)

STARTED = datetime(2026, 11, 28, 10, 0, 0, 123456, tzinfo=UTC)


def body(**overrides: object) -> dict:
    fields: dict = {
        "ready": True,
        "reason": "starting",
        "started_at": STARTED,
        "model": "Audio2Face-3D-v2.3.1-James",
        "fps": 30,
        "gpu_solver": False,
        "busy": False,
        "streams": 3,
    }
    return server.health_body(**{**fields, **overrides})


def test_the_body_is_a_service_health_whether_ready_or_not() -> None:
    ready = ServiceHealth.model_validate(body(version="0.9.0", build="abc1234", peer="a2f"))
    assert (ready.service, ready.version, ready.status, ready.peer, ready.build) == (
        "argus-mask",
        "0.9.0",
        "ok",
        "a2f",
        "abc1234",
    )
    assert ready.started_at == STARTED.replace(microsecond=0)
    starting = ServiceHealth.model_validate(body(ready=False, reason="building the TensorRT engine"))
    assert starting.status == "starting"
    assert not starting.ready  # cortex's own reading agrees with the legacy key
    assert (starting.version, starting.peer, starting.build) == (server.UNKNOWN_VERSION, None, None)


def test_it_speaks_cortexs_health_contract_version() -> None:
    assert server.SERVICE_VERSION == SERVICE_VERSION
    assert server.PEER_NAME.pattern == PEER_NAME_PATTERN


def test_the_legacy_fields_stay_for_the_driver_and_check() -> None:
    """mask's a2f driver reads ready, reason and model; a2f/check.py reads ready and busy."""
    ready = body(busy=True)
    assert ready["ready"] is True and "reason" not in ready
    assert (ready["model"], ready["fps"], ready["gpu_solver"], ready["busy"], ready["streams"]) == (
        "Audio2Face-3D-v2.3.1-James",
        30,
        False,
        True,
        3,
    )
    starting = body(ready=False, reason="downloading network.onnx")
    assert starting["ready"] is False and starting["reason"] == "downloading network.onnx"
    # Through the model too: the extras survive validation and a dump, as a reader that re-serialises sees them.
    dumped = ServiceHealth.model_validate(starting).model_dump(mode="json")
    assert {k: dumped[k] for k in ("ready", "reason", "model", "busy")} == {
        "ready": False,
        "reason": "downloading network.onnx",
        "model": "Audio2Face-3D-v2.3.1-James",
        "busy": False,
    }


@pytest.mark.parametrize(
    ("ready", "said"),
    [(True, None), (False, "the Audio2Face server at {url} is not ready: building the TensorRT engine")],
)
def test_the_driver_reads_the_new_body_as_before(ready: bool, said: str | None) -> None:
    """mask's driver probe, against a server answering exactly what a2f/server.py now answers."""
    app = FastAPI()

    @app.get("/health")
    def health() -> JSONResponse:
        return JSONResponse(body(ready=ready, reason="building the TensorRT engine", peer="a2f"))

    with live_server(app) as url:
        driver = A2FDriver(url)
        why = asyncio.run(driver.check())
    assert why == (said.format(url=url) if said else None)
    assert driver.model == "Audio2Face-3D-v2.3.1-James"


@pytest.mark.parametrize("peer", ["A2F", "a2f_", "-a2f", "a" * 101])
def test_a_bad_peer_name_stops_the_server_at_startup(monkeypatch: pytest.MonkeyPatch, peer: str) -> None:
    monkeypatch.setenv("ARGUS_PEER", peer)
    with pytest.raises(SystemExit, match="ARGUS_PEER"):
        server.Config()


def test_config_reads_the_identity_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGUS_PEER", "a2f")
    monkeypatch.setenv("ARGUS_BUILD", "abc1234")
    monkeypatch.setenv("A2F_VERSION", "0.9.0")
    config = server.Config()
    assert (config.peer, config.build, config.version) == ("a2f", "abc1234", "0.9.0")
    for name in ("ARGUS_PEER", "ARGUS_BUILD", "A2F_VERSION"):
        monkeypatch.delenv(name)
    config = server.Config()
    assert (config.peer, config.build, config.version) == (None, None, server.UNKNOWN_VERSION)


class _Socket:
    """A client that says hello, sends nothing, and ends its stream."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def recv(self) -> str:
        return '{"fps": 30, "sample_rate": 16000}'

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def close(self, code: int, reason: str) -> None:
        pass

    def __aiter__(self):  # noqa: ANN204
        return self

    async def __anext__(self) -> str:
        await asyncio.sleep(1)  # the client is quiet: the worker's broken frame ends the stream first
        return '{"end": true}'


class _GarbledWorker:
    """A live worker whose next frame is too short to unpack."""

    names = ["jawOpen"]

    def __init__(self) -> None:
        self.process = type("P", (), {"returncode": None})()
        self.stopped = False

    async def read(self) -> tuple[bytes, bytes]:
        return b"F", b"\x01"

    async def write(self, kind: bytes, payload: bytes = b"") -> None:
        pass

    async def stop(self) -> None:
        self.stopped = True


def test_a_worker_that_sends_a_malformed_frame_is_stopped_and_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any failure in the worker's stream, not only its death, retires it: its state after a broken frame is unknown."""
    monkeypatch.setenv("A2F_MODEL", server.DEFAULT_MODEL)
    srv = server.Server(server.Config())
    worker = _GarbledWorker()
    srv.worker = worker
    recovered: list[str] = []
    monkeypatch.setattr(srv, "_recover", recovered.append)

    async def worker_for(fps: int) -> _GarbledWorker:
        return worker

    monkeypatch.setattr(srv, "worker_for", worker_for)
    with pytest.raises(server.WorkerDied):
        asyncio.run(srv._stream(_Socket()))
    assert worker.stopped
    assert srv.worker is None
    assert recovered


async def test_a_client_that_stops_reading_is_dropped_not_taken_for_the_model(monkeypatch) -> None:  # noqa: ANN001
    """A client that keeps its socket open but reads nothing: each frame's send gives up, the pump drains the worker
    to its end marker, and the flush ends on time instead of blaming (and reloading) a healthy model."""
    import asyncio  # noqa: PLC0415
    import struct  # noqa: PLC0415

    monkeypatch.setattr(server, "SEND_TIMEOUT_S", 0.05, raising=False)
    frame = struct.pack("<I", 0) + bytes(8) + struct.pack("<2f", 0.1, 0.2)
    marks = [(b"F", frame), (b"F", frame), (b"F", frame), (b"E", b"")]

    class Worker:
        async def read(self) -> tuple[bytes, bytes]:
            return marks.pop(0)

    class Stalled:
        sent = 0

        async def send(self, _message: str) -> None:
            self.sent += 1
            await asyncio.Event().wait()  # the client never reads: the write buffer stays full

    stalled = Stalled()
    await asyncio.wait_for(server.Server._pump(None, Worker(), stalled), 2)
    assert marks == [] and stalled.sent == 1  # the worker was drained; the stalled client was tried once


def test_a_stream_asking_for_another_fps_is_refused_without_reloading(monkeypatch: pytest.MonkeyPatch) -> None:
    """A client-chosen rate used to reload the model (about a second) and could stall the one-stream slot."""
    monkeypatch.setenv("A2F_MODEL", server.DEFAULT_MODEL)
    srv = server.Server(server.Config())
    srv.worker = _GarbledWorker()
    srv.worker.fps = srv.config.fps
    reloaded: list[int] = []

    async def worker_for(fps: int) -> _GarbledWorker:
        reloaded.append(fps)
        return srv.worker

    monkeypatch.setattr(srv, "worker_for", worker_for)

    class OtherRate(_Socket):
        async def recv(self) -> str:
            return '{"fps": 60, "sample_rate": 16000}'

    sock = OtherRate()
    asyncio.run(srv._stream(sock))
    assert reloaded == []
    assert sock.sent and "fps must be" in sock.sent[0]


def test_a_model_download_is_http_only(tmp_path) -> None:  # noqa: ANN001
    """urllib also opens file:: a model URL that is not https is refused before anything is read or written."""
    import pytest  # noqa: PLC0415

    secret = tmp_path / "secret"
    secret.write_bytes(b"not a model")
    with pytest.raises(ValueError, match="not https on huggingface.co"):
        server._download(secret.as_uri(), tmp_path / "model.onnx", lambda *_: None, (1, "0" * 64))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["secret"]


def test_prepare_passes_timeout_to_trtexec_and_cleans_up_on_timeout(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    import json  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    import pytest  # noqa: PLC0415

    cfg = server.Config()
    cfg.data = tmp_path
    cfg.trtexec = "trtexec"
    model_dir = cfg.data / "models" / f"{cfg.repo.split('/')[-1]}@{cfg.revision[:12]}"
    model_dir.mkdir(parents=True)
    for name in server.MODEL_FILES:
        (model_dir / name).write_bytes(b"{}" if name.endswith(".json") else b"data")
    (model_dir / "trt_info.json").write_text(json.dumps({"defaults": {}, "trt_build_param": {"base": ["--fp16"]}}))
    monkeypatch.setattr(server, "_gpu_name", lambda: "gpu0")
    seen: list[dict] = []

    def timed_out(cmd, **kwargs):  # noqa: ANN001, ANN003, ANN202
        seen.append(kwargs)
        for arg in cmd:
            if arg.startswith("--saveEngine="):
                from pathlib import Path  # noqa: PLC0415

                Path(arg.split("=", 1)[1]).write_bytes(b"partial")
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 0))

    monkeypatch.setattr(server.subprocess, "run", timed_out)
    with pytest.raises(RuntimeError, match="timed out"):
        server.prepare(cfg, lambda _phase: None)
    assert len(seen) == 1
    assert isinstance(seen[0].get("timeout"), (int, float)) and seen[0]["timeout"] > 0
    assert list(model_dir.glob("*.part")) == []
