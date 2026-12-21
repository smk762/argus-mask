"""The Audio2Face server: audio in, ARKit blendshape weights out, over one WebSocket.

It is the other end of argus-mask's ``a2f`` driver (``src/argus_mask/drivers/a2f.py``):

* ``GET /health`` -> 200, argus-cortex's ``ServiceHealth`` (``status`` ``ok`` or ``starting``) with the
  server's own fields beside it: ``{"ready": bool, "model": str, "reason": str?, "busy": bool, ...}``
* ``WS /drive``, one stream at a time:

  - client -> ``{"fps": 30, "sample_rate": 16000}``
  - server -> ``{"blendshapes": [name, ...]}``: the order of every frame's weights
  - client -> 16 kHz mono ``f32le`` PCM (binary), as it arrives
  - server -> ``{"i": n, "weights": [...]}``, one per finished frame, in order
  - client -> ``{"end": true}``; the server sends the remaining frames, then ``{"end": true}``
  - any failure -> ``{"error": "..."}`` and the socket closes

This process owns the network and the first-start work (download the model, build the
TensorRT engine). The model itself runs in ``a2f-worker``, a child process that keeps it
loaded and is reset between streams. Nothing here imports CUDA.

Config (environment): ``A2F_MODEL`` (mark | claire | james), ``A2F_GPU_SOLVER`` (0 | 1),
``A2F_PORT`` (8112), ``A2F_HOST`` (0.0.0.0), ``A2F_DATA`` (/data), ``A2F_FPS`` (the frame
rate the worker is warmed for, 30), ``A2F_TOKEN`` (required: ``WS /drive`` needs
``Authorization: Bearer <token>``, mask's ``ARGUS_MASK_A2F_TOKEN``; unset, every stream is refused). For ``/health``: ``ARGUS_PEER`` (the container's ``argus.peer`` label),
``ARGUS_BUILD`` (the image's build id) and ``A2F_VERSION`` (the argus-mask version it was built from).

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import math
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import websockets
from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

SAMPLE_RATE = 16000
MAX_FPS = 240
HELLO_TIMEOUT_S = 10.0
WORKER_START_TIMEOUT_S = 120.0
FLUSH_TIMEOUT_S = 60.0
# The longest one frame may wait on a client that has stopped reading: then it counts as gone, so a stalled client
# is never taken for a model that did not finish, nor makes the server reload a healthy one.
SEND_TIMEOUT_S = 10.0
RETRY_S = 30.0
# The image runs Python 3.10, where asyncio.wait_for raises asyncio.TimeoutError, which is not yet
# the builtin TimeoutError (they are one class from 3.11). Catch both, or a timeout escapes.
TIMEOUT = (TimeoutError, asyncio.TimeoutError)  # noqa: UP041
MAX_MESSAGE = 2**22  # 4 MiB: about a minute of audio in one chunk

# /health is argus-cortex's ServiceHealth (argus_cortex.service), built here by hand: this image has no
# argus-cortex. tests/test_a2f_health.py validates health_body() with cortex's own model, so the two cannot drift.
SERVICE = "argus-mask"
NO_TOKEN = (
    "A2F_TOKEN is not set on the Audio2Face server, so it refuses every stream: give it one (openssl rand -hex 32), "
    "set argus-mask's ARGUS_MASK_A2F_TOKEN to the same value, and restart both (compose: A2F_TOKEN in .env sets both)"
)
SERVICE_VERSION = "1.1"
UNKNOWN_VERSION = "0.0.0+unknown"  # what cortex reports for a package it cannot find
PEER_NAME = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")  # argus_cortex.peers.PEER_NAME_PATTERN

# The regression models, one per character. Revisions are pinned so a changed upstream repo
# cannot change what a deployment runs. None of these is gated; Audio2Emotion (which is) is
# never downloaded.
# james, not mark: on real speech mark holds the jaw to one side (see README, "Which model").
DEFAULT_MODEL = "james"
MODELS = {
    "mark": ("nvidia/Audio2Face-3D-v2.3-Mark", "5451728e07378df93b04523279e134a9993ae71b"),
    "claire": ("nvidia/Audio2Face-3D-v2.3.1-Claire", "a46eafb067adfdd7cc8f5c7941586b309004561c"),
    "james": ("nvidia/Audio2Face-3D-v2.3.1-James", "327d000d9f76e370014a9b7467b23ea36846b680"),
}
MODEL_FILES = (
    "network_info.json",
    "trt_info.json",
    "model_config.json",
    "bs_skin_config.json",
    "bs_tongue_config.json",
    "bs_tongue.npz",
    "implicit_emo_db.npz",
    "bs_skin.npz",
    "model_data.npz",
    "network.onnx",
)
# Each model file's size and sha256 at its pinned revision (the LFS oid, or the sha256 of the file the revision's
# git blob holds): a download is installed only if it matches, so a cut-short or altered file is never a model.
MODEL_DIGESTS = {
    "mark": {
        "network_info.json": (1015, "10423b97032e6f213d0d4d886a693723b74bc616e9fcb27fe52c1f14b1cd3f73"),
        "trt_info.json": (506, "b288b5bba1e9eb0a1c49db0d3e182203d303c3ff26b8a6a284a3879b01758d0a"),
        "model_config.json": (984, "4fe4d3423857843cf524abd429f34db25db6dfd97efb31264fb36087764ad714"),
        "bs_skin_config.json": (4944, "8692be1ea81720800d042e4985b5952bb0be3b76794f29edf0de4f9dd9c07a40"),
        "bs_tongue_config.json": (1870, "dd190bb5a73598230b67c2fb56c03b3f936fc979a1ad1f90a57552781fbfb020"),
        "bs_tongue.npz": (1147669, "ae9f0cdade93c0e0037f9e61b125a02709b8eb133eb857d348065a847e5f0d47"),
        "implicit_emo_db.npz": (1319768, "ec07bdf65ea52b6c348e637021a5933b663fae52acf5ff45c11726c1057d5130"),
        "bs_skin.npz": (39182291, "95fbe12499271a9c1ca0d718262fad76d6218f026a450d07006c6b70bc001cc5"),
        "model_data.npz": (203797682, "03790f24942ec26796ce101c2e238eb7ff5c1bb94a6c14a840ffcd530d3a301e"),
        "network.onnx": (75751144, "dcd16d3b1affb090d4da1ba88791faa6bcd755f97c853b3b667abad9be15cb4b"),
    },
    "claire": {
        "network_info.json": (1017, "41b49f603139c2b52f395793480cc830685634cc94955bbad80121787a36fc21"),
        "trt_info.json": (506, "b288b5bba1e9eb0a1c49db0d3e182203d303c3ff26b8a6a284a3879b01758d0a"),
        "model_config.json": (980, "8d0da080d3960177f920b5aa1734da86715d9ed2c307e6245c12525f2066b800"),
        "bs_skin_config.json": (4944, "8580023e66336320e3802efe5c9be8a72fd5aa6162561d27225a056565345e4c"),
        "bs_tongue_config.json": (1871, "9ef4d5ee664cb0975624de11b689b374c69d74b99126297ac4bdd58b9470a750"),
        "bs_tongue.npz": (1147669, "82032cb3a4f08d1f6e543ce80e8d9587aca8394b8cc009384ef21db19a90450e"),
        "implicit_emo_db.npz": (1713860, "562ee9fac5eded20753eb40230519a7304156c177f52d9aa44580d5cf57c0447"),
        "bs_skin.npz": (39182291, "cc94a937af9438f007b811b3f686015d7e96fc0ce964974905e130724ff1c4db"),
        "model_data.npz": (106350002, "4c2205365533790add8219170b9505960e31d2fca82708f2e3db31c5ccf092a4"),
        "network.onnx": (159044772, "6bb7a3a3c22491960e71a14742891e0d7205d7c80414aebe326cad82fd6867c3"),
    },
    "james": {
        "network_info.json": (1016, "f762f3efe2f713e7ba061e3acd1f04bb944e833c6b46e318c2b35ce7194972d7"),
        "trt_info.json": (506, "b288b5bba1e9eb0a1c49db0d3e182203d303c3ff26b8a6a284a3879b01758d0a"),
        "model_config.json": (979, "f139208bffd36422338606018e7972db5f4ba4149112d08930ba1ccd2212bef4"),
        "bs_skin_config.json": (4944, "cdd6a8c71021e8180bb4834db4f29fb27f04931f146960c9f52bed75e49ee5f4"),
        "bs_tongue_config.json": (1870, "ca9de8af1767deadc2f9c4f5e5ec589f56a38f0d5856412a6882a97a59b27283"),
        "bs_tongue.npz": (1147669, "34fc3d8119b72f8a2a06b9cf32b9fd7dfc13a3a59f63ac5a13ce13a13566a203"),
        "implicit_emo_db.npz": (3066024, "ec65a8f8a2e282f01363887bfd900d97d3c83f3bf30e8c36318e8c1d91f036bb"),
        "bs_skin.npz": (15297551, "c5f32fd7a8bdf71d870bf8728d61e3e5b6cba137d926d3b80435f017665d17e0"),
        "model_data.npz": (41969114, "c06e7578ce632aab1615650204abee740d8bbea3f076408b48666a5b3ee4b2e8"),
        "network.onnx": (159044768, "acc43e2aade1f573c462b9930d031cc9f7db32ee69ac5aafe47be777f9b543ac"),
    },
}


def log(message: str) -> None:
    print(f"a2f-server: {message}", file=sys.stderr, flush=True)


# nosemgrep: cortex-copy - standalone sidecar image, no argus-cortex dep; exits on a bad value
def env_flag(name: str) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if raw in ("", "0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    raise SystemExit(f"{name}={raw!r} is not a flag: use 0 or 1")


def env_int(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise SystemExit(f"{name}={raw!r} is not a whole number") from None
    if not low <= value <= high:
        raise SystemExit(f"{name}={value} is outside {low}..{high}")
    return value


class Config:
    def __init__(self) -> None:
        self.model = os.environ.get("A2F_MODEL", DEFAULT_MODEL).strip().lower() or DEFAULT_MODEL
        if self.model not in MODELS:
            raise SystemExit(f"A2F_MODEL={self.model!r}: choose one of {', '.join(MODELS)}")
        self.repo, self.revision = MODELS[self.model]
        self.gpu_solver = env_flag("A2F_GPU_SOLVER")
        self.port = env_int("A2F_PORT", 8112, 1, 65535)
        self.host = os.environ.get("A2F_HOST", "0.0.0.0").strip() or "0.0.0.0"  # noqa: S104 - a container
        self.fps = env_int("A2F_FPS", 30, 1, MAX_FPS)
        self.data = Path(os.environ.get("A2F_DATA", "/data"))
        # The shared secret WS /drive asks for. Unset, every stream is refused: the server listens on every address of
        # its container, so it cannot tell that only this host reaches it, and there is no opt-out.
        self.token = os.environ.get("A2F_TOKEN", "").strip()
        self.worker = os.environ.get("A2F_WORKER", "a2f-worker")
        self.trtexec = os.environ.get("A2F_TRTEXEC", "trtexec")
        self.trt_version = os.environ.get("A2F_TRT_VERSION", "unknown")
        self.version = os.environ.get("A2F_VERSION", "").strip()[:100] or UNKNOWN_VERSION
        self.build = os.environ.get("ARGUS_BUILD", "").strip()[:200] or None
        self.peer = os.environ.get("ARGUS_PEER", "").strip() or None
        if self.peer is not None and (len(self.peer) > 100 or not PEER_NAME.match(self.peer)):
            raise SystemExit(f"ARGUS_PEER={self.peer!r} is not a peer name: lower-case words joined by '-'")


def token_matches(header: str | None, token: str) -> bool:
    """Whether an ``Authorization`` header carries *token*, compared in constant time. An unset token never matches."""
    if not token:
        return False
    return hmac.compare_digest((header or "").encode(), f"Bearer {token}".encode())


def _utc_text(moment: datetime) -> str:
    utc = moment.astimezone(timezone.utc)  # noqa: UP017 - the image runs Python 3.10, which has no datetime.UTC
    return utc.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def health_body(
    *,
    ready: bool,
    reason: str,
    started_at: datetime,
    model: str,
    fps: int,
    gpu_solver: bool,
    busy: bool,
    streams: int,
    version: str = UNKNOWN_VERSION,
    build: str | None = None,
    peer: str | None = None,
) -> dict:
    """The ``GET /health`` body: a ``ServiceHealth`` and, beside it, the fields this server has always sent.

    ``status`` is ``ok`` once the model is loaded and ``starting`` until then (downloading, building the engine,
    loading, or retrying after a failure), with the reason in ``reason``. The HTTP status stays 200 either way:
    readers that take any answer as "up" (the image's healthcheck, argus-iris's container resident) keep reading
    a server that is busy building its engine as up, and the suite directory reads ``status`` from the body.
    """
    body: dict = {
        # argus-cortex ServiceHealth
        "service_version": SERVICE_VERSION,
        "service": SERVICE,
        "version": version,
        "status": "ok" if ready else "starting",
        "started_at": _utc_text(started_at),
        "wire": {},
        "capabilities": [],
        "checks": {},
        "read_only": False,
        "build": build,
        "peer": peer,
        # this server's own, read by mask's a2f driver and a2f/check.py
        "ready": ready,
        "model": model,
        "fps": fps,
        "gpu_solver": gpu_solver,
        "busy": busy,
        "streams": streams,
    }
    if not ready:
        body["reason"] = reason
    return body


# ---- first start: the model and its engine ------------------------------------------------


# Model files come from Hugging Face, which hands each download on to its own CDN (cdn-lfs.huggingface.co, *.hf.co).
MODEL_HOSTS = ("huggingface.co", "hf.co")


def _model_url(url: str) -> None:
    """Refuse anything but https to Hugging Face and its CDN: urllib also opens file:, ftp: and data:, and goes
    wherever a redirect tells it."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not any(host == h or host.endswith("." + h) for h in MODEL_HOSTS):
        raise ValueError(
            f"{url!r} is not https on huggingface.co or its CDN: model files come only from there. If Hugging Face "
            "moved its downloads, add the new host to MODEL_HOSTS"
        )


class _ModelRedirects(urllib.request.HTTPRedirectHandler):
    """Every redirect checked as the first URL was, before it is followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201, PLR0913 - urllib's
        _model_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _https_opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    """An opener for https alone, and *handlers*: build_opener's would also open file:, ftp: and data:, and follow a
    redirect to ftp:. Any other scheme fails with URLError("unknown url type"). Proxies from the environment are used
    for https only."""
    proxies = {k: v for k, v in urllib.request.getproxies().items() if k == "https"}
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(proxies),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
        *handlers,
    ):
        opener.add_handler(handler)
    return opener


_MODEL_OPENER = _https_opener(_ModelRedirects())


def _download(url: str, dest: Path, progress, digest: tuple[int, str]) -> None:  # noqa: ANN001
    """Fetch *url* to *dest* through a ``.part`` file, so a killed download is never mistaken for a model.

    *digest* is the file's pinned ``(size, sha256)``: the file is installed only if both match, whatever the reply's
    Content-Length said (a close-delimited reply cut short ends like a whole one).
    """
    _model_url(url)
    size, sha256 = digest
    part = dest.with_name(dest.name + ".part")
    hasher = hashlib.sha256()
    # nosemgrep: urllib-scheme-allowlist - _model_url allows https to MODEL_HOSTS only; _MODEL_OPENER opens nothing else
    request = urllib.request.Request(url, headers={"User-Agent": "argus-mask-a2f"})  # noqa: S310 - checked above
    with _MODEL_OPENER.open(request, timeout=60) as reply, part.open("wb") as out:
        done = 0
        while done <= size:  # one byte over is enough to refuse it: never fill the disk
            block = reply.read(1 << 20)
            if not block:
                break
            out.write(block)
            hasher.update(block)
            done += len(block)
            progress(min(done, size), size)
    got = hasher.hexdigest()
    if done != size or got != sha256:
        part.unlink(missing_ok=True)
        raise OSError(
            f"{dest.name}: got {done} bytes with sha256 {got}, expected {size} bytes with sha256 {sha256}: the "
            "download was cut short or changed on the way. Restart the server to fetch it again; if it fails the same "
            "way, check the revision pinned in MODELS still serves this file"
        )
    part.replace(dest)


def _gpu_name() -> str:
    try:
        out = subprocess.run(  # noqa: S603
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader", "-i", "0"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"no NVIDIA GPU is visible (run the container with --gpus all): {exc}") from exc
    name = out.strip().splitlines()[0].strip() if out.strip() else ""
    if not name:
        raise RuntimeError("no NVIDIA GPU is visible (run the container with --gpus all)")
    return name


def prepare(config: Config, phase) -> Path:  # noqa: ANN001
    """Download the model and build its engine if either is missing. Returns the model JSON the worker loads.

    Blocking; run in a thread. *phase* is called with a sentence describing what is happening.
    """
    model_dir = config.data / "models" / f"{config.repo.split('/')[-1]}@{config.revision[:12]}"
    model_dir.mkdir(parents=True, exist_ok=True)
    missing = [name for name in MODEL_FILES if not (model_dir / name).is_file()]
    for number, name in enumerate(missing, 1):
        label = f"downloading {config.repo} ({number} of {len(missing)}: {name})"
        phase(label)
        log(label)

        def progress(done: int, total: int, label: str = label) -> None:
            phase(f"{label}, {done >> 20} of {total >> 20} MB" if total else label)

        url = f"https://huggingface.co/{config.repo}/resolve/{config.revision}/{name}"
        _download(url, model_dir / name, progress, MODEL_DIGESTS[config.model][name])

    # A TensorRT engine only runs on the GPU model and TensorRT version it was built with,
    # so both are in its file name: a new card or image builds a new engine beside the old one.
    gpu = _gpu_name()
    key = re.sub(r"[^a-z0-9.]+", "-", f"b1-trt{config.trt_version}-{gpu}".lower()).strip("-")
    engine = model_dir / f"network-{key}.trt"
    if not engine.is_file():
        info = json.loads((model_dir / "trt_info.json").read_text())
        # The SDK's defaults build for up to 128 simultaneous tracks. This server runs one,
        # and a batch-1 engine holds 0.6 GB of VRAM where the default holds 1.4 GB.
        sizes = {**info.get("defaults", {}), "MAX_BATCH_SIZE": 1, "OPT_BATCH_SIZE": 1}
        args = [arg.format(**sizes) for group in info["trt_build_param"].values() for arg in group]
        part = engine.with_name(engine.name + ".part")
        log_path = model_dir / f"trtexec-{key}.log"
        label = f"building the TensorRT engine for {gpu} (about a minute)"
        phase(label)
        log(label)
        started = time.monotonic()
        with log_path.open("w") as out:
            try:
                result = subprocess.run(  # noqa: S603
                    [config.trtexec, f"--onnx={model_dir / 'network.onnx'}", f"--saveEngine={part}", "--device=0", *args],
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    check=False,
                    timeout=900,
                )
            except subprocess.TimeoutExpired as exc:
                part.unlink(missing_ok=True)
                raise RuntimeError(f"trtexec timed out after 900 s (full log: {log_path})") from exc
        if result.returncode != 0 or not part.is_file():
            part.unlink(missing_ok=True)
            lines = log_path.read_text(errors="replace").splitlines()
            first = next((line for line in lines if "[E]" in line), lines[-1] if lines else "no output")
            raise RuntimeError(f"trtexec failed (exit {result.returncode}): {first[:300]} (full log: {log_path})")
        part.replace(engine)
        log(f"engine built in {time.monotonic() - started:.0f} s: {engine}")

    model_json = model_dir / f"a2f-{key}.json"
    # Written aside and renamed in, like the engine: a write cut short never leaves half a file under the name the
    # worker loads.
    json_part = model_json.with_name(model_json.name + ".part")
    try:
        json_part.write_text(
            json.dumps(
                {
                    "networkInfoPath": "network_info.json",
                    "networkPath": engine.name,
                    "emotionDatabasePath": "implicit_emo_db.npz",
                    "modelConfigPath": "model_config.json",
                    "modelDataPath": "model_data.npz",
                    "blendshapePaths": {
                        "skin": {"config": "bs_skin_config.json", "data": "bs_skin.npz"},
                        "tongue": {"config": "bs_tongue_config.json", "data": "bs_tongue.npz"},
                    },
                },
                indent=2,
            )
        )
        json_part.replace(model_json)
    finally:
        json_part.unlink(missing_ok=True)
    return model_json


# ---- the worker process -------------------------------------------------------------------


class WorkerDied(RuntimeError):
    pass


class Worker:
    """One ``a2f-worker`` child: a model held loaded, driven over its stdin and stdout."""

    def __init__(self, process: asyncio.subprocess.Process, fps: int) -> None:
        self.process = process
        self.fps = fps
        self.names: list[str] = []

    @classmethod
    async def start(cls, config: Config, model_json: Path, fps: int) -> Worker:
        args = [str(model_json), "--fps", str(fps)] + (["--gpu-solver"] if config.gpu_solver else [])
        process = await asyncio.create_subprocess_exec(
            config.worker, *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
        )
        worker = cls(process, fps)
        try:
            kind, payload = await asyncio.wait_for(worker.read(), WORKER_START_TIMEOUT_S)
            if kind != b"H":
                raise WorkerDied(f"the worker opened with {kind!r}, not its hello")
            worker.names = [str(name) for name in json.loads(payload)["names"]]
        except BaseException:
            await worker.stop()
            raise
        return worker

    async def read(self) -> tuple[bytes, bytes]:
        """The worker's next message. Raises :class:`WorkerDied` on its error message or exit."""
        assert self.process.stdout is not None  # noqa: S101
        try:
            header = await self.process.stdout.readexactly(5)
            payload = await self.process.stdout.readexactly(struct.unpack("<I", header[1:])[0])
        except asyncio.IncompleteReadError as exc:
            with contextlib.suppress(*TIMEOUT):
                await asyncio.wait_for(self.process.wait(), 2)
            raise WorkerDied(f"the worker exited (code {self.process.returncode})") from exc
        if header[:1] == b"X":
            raise WorkerDied(payload.decode(errors="replace"))
        return header[:1], payload

    async def write(self, kind: bytes, payload: bytes = b"") -> None:
        assert self.process.stdin is not None  # noqa: S101
        try:
            self.process.stdin.write(kind + struct.pack("<I", len(payload)) + payload)
            await self.process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise WorkerDied("the worker is gone") from exc

    async def stop(self) -> None:
        stdin = self.process.stdin
        if stdin is not None:
            with contextlib.suppress(OSError):
                stdin.close()
            # Retrieve the pipe's own error (a dead worker breaks it) so asyncio does not log it.
            with contextlib.suppress(OSError):
                await stdin.wait_closed()
        if self.process.returncode is not None:
            return
        try:
            await asyncio.wait_for(self.process.wait(), 5)
        except TIMEOUT:
            self.process.kill()
            await self.process.wait()


# ---- the server ---------------------------------------------------------------------------


class Server:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.phase = "starting"
        self.started_at = datetime.now(timezone.utc)  # noqa: UP017 - the image runs Python 3.10, which has no datetime.UTC
        self.model_json: Path | None = None
        self.worker: Worker | None = None
        self.busy = asyncio.Lock()
        self.streams = 0
        self._recovery: asyncio.Task | None = None
        self._watchers: set[asyncio.Task] = set()
        self._closing = False

    @property
    def ready(self) -> bool:
        return self.worker is not None and self.worker.process.returncode is None

    def health(self) -> dict:
        body = health_body(
            ready=self.ready,
            reason=self.phase,
            started_at=self.started_at,
            model=self.config.repo.split("/")[-1],
            fps=self.worker.fps if self.worker else self.config.fps,
            gpu_solver=self.config.gpu_solver,
            busy=self.busy.locked(),
            streams=self.streams,
            version=self.config.version,
            build=self.config.build,
            peer=self.config.peer,
        )
        if not self.config.token:  # loaded or not, it takes no stream: mask's driver shows this reason
            body |= {"status": "degraded", "ready": False, "reason": NO_TOKEN}
        return body

    async def bring_up(self) -> None:
        """Download, build and load, retrying until it works. ``/health`` says where it is."""
        loop = asyncio.get_running_loop()

        def phase(text: str) -> None:
            loop.call_soon_threadsafe(setattr, self, "phase", text)

        while True:
            try:
                if self.model_json is None:
                    self.model_json = await asyncio.to_thread(prepare, self.config, phase)
                self.phase = "loading the model"
                worker = await Worker.start(self.config, self.model_json, self.config.fps)
            except Exception as exc:  # noqa: BLE001 - any start-up failure retries; CancelledError still propagates
                self.phase = f"failed, retrying in {RETRY_S:g} s: {exc}"
                log(self.phase)
                await asyncio.sleep(RETRY_S)
                continue
            self._adopt(worker)
            log(f"ready: {self.config.repo} at {worker.fps} fps, {len(worker.names)} weights")
            return

    def _adopt(self, worker: Worker) -> None:
        """Make *worker* the loaded model, and notice if it exits while nothing is using it."""
        self.worker = worker

        async def watch() -> None:
            code = await worker.process.wait()
            if self.worker is worker and not self._closing:
                self.worker = None
                self._recover(f"the worker exited on its own (code {code})")

        task = asyncio.get_running_loop().create_task(watch())
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)

    async def worker_for(self, fps: int) -> Worker:
        """The loaded worker, reloaded first if the stream wants another frame rate."""
        assert self.model_json is not None and self.worker is not None  # noqa: S101
        if self.worker.fps == fps:
            return self.worker
        old, self.worker = self.worker, None
        self.phase = f"loading the model at {fps} fps"
        log(f"reloading the worker for {fps} fps (was {old.fps})")
        await old.stop()
        try:
            worker = await Worker.start(self.config, self.model_json, fps)
        except Exception as exc:  # noqa: BLE001 - any start-up failure recovers; CancelledError still propagates
            self._recover(f"could not load the model at {fps} fps: {exc}")
            raise WorkerDied(f"could not load the model at {fps} fps: {exc}") from exc
        self._adopt(worker)
        return worker

    def _recover(self, why: str) -> None:
        """Bring a fresh worker up in the background; ``/health`` is not ready until it is."""
        if self._closing or (self._recovery is not None and not self._recovery.done()):
            return
        log(f"restarting the model: {why}")
        self.phase = "restarting the model after a failure"
        self._recovery = asyncio.get_running_loop().create_task(self.bring_up())

    def process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        def reply(status: int, text: str, body: dict) -> Response:
            raw = json.dumps(body).encode()
            headers = Headers({"Content-Type": "application/json", "Content-Length": str(len(raw))})
            return Response(status, text, headers, raw)

        path = request.path.split("?", 1)[0]
        if path == "/health":
            return reply(200, "OK", self.health())
        if path != "/drive":
            return reply(404, "Not Found", {"error": "not found"})
        # A browser always names the page that opened a socket; the mask server never does.
        # Refusing every Origin keeps a web page from driving the GPU through a visitor's browser.
        if request.headers.get("Origin"):
            return reply(403, "Forbidden", {"error": "browsers may not open this socket"})
        if not token_matches(request.headers.get("Authorization"), self.config.token):
            if not self.config.token:
                return reply(503, "Service Unavailable", {"error": NO_TOKEN})
            return reply(
                401,
                "Unauthorized",
                {"error": "this server needs its token: set ARGUS_MASK_A2F_TOKEN to the server's A2F_TOKEN"},
            )
        return None

    async def drive(self, ws: ServerConnection) -> None:
        if self.busy.locked():
            # Take the client's opening message first, so the refusal arrives as the answer to
            # it and not as a socket that closed while the client was still writing.
            with contextlib.suppress(*TIMEOUT, websockets.ConnectionClosed):
                await asyncio.wait_for(ws.recv(), 2)
            await self._refuse(ws, "busy: this server runs one stream at a time", code=1013)
            return
        async with self.busy:
            try:
                await self._stream(ws)
            except websockets.ConnectionClosed:
                pass
            except WorkerDied as exc:
                log(f"the worker failed: {exc}")
                await self._refuse(ws, f"the model failed: {exc}", code=1011)

    @staticmethod
    async def _refuse(ws: ServerConnection, reason: str, *, code: int = 1008) -> None:
        with contextlib.suppress(websockets.ConnectionClosed):
            await ws.send(json.dumps({"error": reason}))
            await ws.close(code, reason[:120])

    async def _stream(self, ws: ServerConnection) -> None:
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), HELLO_TIMEOUT_S))
        except (*TIMEOUT, ValueError, UnicodeDecodeError):
            await self._refuse(ws, 'the first message must be {"fps": n, "sample_rate": 16000}')
            return
        fps = hello.get("fps") if isinstance(hello, dict) else None
        if not isinstance(fps, int) or isinstance(fps, bool) or not 1 <= fps <= MAX_FPS:
            await self._refuse(ws, f"fps must be a whole number from 1 to {MAX_FPS}")
            return
        if hello.get("sample_rate") != SAMPLE_RATE:
            await self._refuse(ws, f"sample_rate must be {SAMPLE_RATE}: resample before sending")
            return
        if not self.ready:
            await self._refuse(ws, f"not ready: {self.phase}", code=1013)
            return

        worker = await self.worker_for(fps)
        await ws.send(json.dumps({"blendshapes": worker.names}))
        self.streams += 1
        # The client's messages and the worker's frames are watched together, so a worker that dies
        # while the client is quiet (a pause in speech) is reported at once, not on the next write.
        pump = asyncio.create_task(self._pump(worker, ws))
        receive = asyncio.create_task(self._receive(ws, worker))
        try:
            done, _ = await asyncio.wait({pump, receive}, return_when=asyncio.FIRST_COMPLETED)
            if receive in done:
                try:
                    receive.result()
                except ValueError as exc:
                    await self._refuse(ws, str(exc))
            # Otherwise the pump ended first: the worker failed, and the flush below reports it.
        finally:
            if not receive.done():
                receive.cancel()
                await asyncio.gather(receive, return_exceptions=True)
            # Whether the client finished, vanished or sent nonsense, the worker's stream is
            # ended and drained, so the next stream starts from a reset model.
            failure = None
            try:
                if not pump.done():
                    await worker.write(b"E")
                await asyncio.wait_for(pump, FLUSH_TIMEOUT_S)
            except TIMEOUT:
                failure = f"the model did not finish within {FLUSH_TIMEOUT_S:g} s"
            except WorkerDied as exc:
                failure = str(exc)
            except Exception as exc:  # noqa: BLE001 - a frame that would not unpack, say: the worker's state is unknown
                failure = f"the model's stream broke: {exc!r}"
            if failure is not None:
                pump.cancel()
                if self.worker is worker:
                    self.worker = None
                await worker.stop()
                self._recover(failure)
                raise WorkerDied(failure)

    @staticmethod
    async def _receive(ws: ServerConnection, worker: Worker) -> None:
        """Pass the client's audio to the worker until it sends ``{"end": true}`` or goes away."""
        async for message in ws:
            if isinstance(message, bytes):
                if len(message) % 4:
                    raise ValueError("audio must be whole float32 samples")
                if message:
                    await worker.write(b"A", message)
                continue
            body = json.loads(message)
            if isinstance(body, dict) and body.get("end"):
                return
            raise ValueError('a text message must be {"end": true}')

    async def _pump(self, worker: Worker, ws: ServerConnection) -> None:
        """Forward the worker's frames until it reports the stream flushed.

        Keeps reading after the client has gone, or has stopped reading for ``SEND_TIMEOUT_S``: the worker must
        reach its end marker, and only the worker can make the flush late.
        """
        gone = False
        while True:
            kind, payload = await worker.read()
            if kind == b"E":
                if not gone:
                    with contextlib.suppress(websockets.ConnectionClosed, *TIMEOUT):
                        await asyncio.wait_for(ws.send(json.dumps({"end": True})), SEND_TIMEOUT_S)
                return
            if kind != b"F" or gone:
                continue
            index = struct.unpack_from("<I", payload)[0]
            weights = struct.unpack_from(f"<{(len(payload) - 12) // 4}f", payload, 12)
            message = {"i": index, "weights": [round(w, 4) if math.isfinite(w) else 0.0 for w in weights]}
            try:
                await asyncio.wait_for(ws.send(json.dumps(message, separators=(",", ":"))), SEND_TIMEOUT_S)
            except websockets.ConnectionClosed:
                gone = True
            except TIMEOUT:  # the client stopped reading: drop it, keep draining the worker
                gone = True
                log(
                    f"the client read nothing for {SEND_TIMEOUT_S:g} s at frame {index}: dropped it, the model drains on"
                )

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        stop = loop.create_future()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, lambda: stop.done() or stop.set_result(None))
        bring_up = asyncio.create_task(self.bring_up())
        async with serve(
            self.drive, self.config.host, self.config.port, process_request=self.process_request, max_size=MAX_MESSAGE
        ):
            log(f"listening on {self.config.host}:{self.config.port} (model {self.config.model})")
            if not self.config.token:
                log(NO_TOKEN)
            await stop
        self._closing = True
        bring_up.cancel()
        if self._recovery is not None:
            self._recovery.cancel()
        if self.worker is not None:
            await self.worker.stop()


def main() -> None:
    config = Config()
    if shutil.which(config.worker) is None:
        raise SystemExit(f"{config.worker} is not on PATH")
    asyncio.run(Server(config).run())


if __name__ == "__main__":
    main()
