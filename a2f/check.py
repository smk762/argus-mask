"""Check a running Audio2Face server against the /drive protocol, with real audio.

    A2F_TOKEN=<the server's> python a2f/check.py http://127.0.0.1:8112 speech-16k-mono.wav

Needs ``websockets`` (argus-mask's ``[a2f]`` extra has it) and a 16 kHz mono 16-bit WAV of
speech. It is a live check, not a unit test: it needs the GPU and the model, so it is run by
hand. Exits non-zero if any check fails.

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import array
import asyncio
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave

import websockets

RATE = 16000
MAX_REPLY_BYTES = 1 << 20  # /health is a small JSON object; more than this is not that reply
DEADLINE_S = 5.0  # timeout= on open is per socket operation; this bounds the whole GET


def load(path: str) -> bytes:
    with wave.open(path) as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, 1, 2):
            raise SystemExit(f"{path}: need 16 kHz mono 16-bit")
        samples = array.array("h")
        samples.frombytes(wav.readframes(wav.getnframes()))
    return array.array("f", (s / 32768.0 for s in samples)).tobytes()


def get(url: str) -> tuple[int, dict]:
    """The status and JSON body; status 0 when the server can't be reached, ``{}`` for a body that isn't an object."""
    try:
        scheme = urllib.parse.urlsplit(url).scheme
    except ValueError as exc:  # an unclosed IPv6 bracket, say
        return 0, {"error": f"{url!r} is not a URL ({exc}): give the server's address, e.g. http://localhost:8112"}
    if scheme not in ("http", "https"):  # urllib also opens file:, ftp: and data:
        return 0, {"error": f"{url!r} is not http(s): give the server's address, e.g. http://localhost:8112"}
    opener = urllib.request.OpenerDirector()  # http(s) only, so a redirect cannot switch scheme; no proxy
    for handler in (
        urllib.request.UnknownHandler,
        urllib.request.HTTPHandler,
        urllib.request.HTTPSHandler,
        urllib.request.HTTPDefaultErrorHandler,
        urllib.request.HTTPRedirectHandler,
        urllib.request.HTTPErrorProcessor,
    ):
        opener.add_handler(handler())
    try:
        deadline = time.monotonic() + DEADLINE_S
        with opener.open(url, timeout=DEADLINE_S) as reply:
            status, raw = reply.status, _read_reply(reply, deadline, url)
            if isinstance(raw, dict):
                return 0, raw
            length = reply.headers.get("Content-Length")
            if length is not None and length.isdigit() and len(raw) < int(length):
                raise http.client.IncompleteRead(raw, int(length) - len(raw))
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except OSError as exc:  # URLError, refused, timed out
        return 0, {"error": str(getattr(exc, "reason", exc))}
    except http.client.HTTPException as exc:  # not HTTP on that port, or the reply was cut short
        return 0, {
            "error": f"{url} did not answer as HTTP ({type(exc).__name__}: {exc}): check the address is the "
            "Audio2Face server's port and that the server is up"
        }
    try:
        body = json.loads(raw)
    except ValueError:
        return status, {}
    return status, body if isinstance(body, dict) else {}


def _reply_socket(reply: object) -> object | None:
    """The open socket backing an HTTPResponse (or wrapper around one), if any."""
    obj = reply
    for _ in range(5):
        if getattr(obj, "closed", False) or getattr(obj, "_closed", False):
            return None
        if hasattr(obj, "settimeout"):
            return obj
        for attr in ("fp", "raw", "_sock"):
            nxt = getattr(obj, attr, None)
            if nxt is not None:
                obj = nxt
                break
        else:
            return None
    return None


def _read_reply(reply: object, deadline: float, url: str) -> bytes | dict:
    """The body, or an error dict when it is over the size cap or the deadline."""
    read = getattr(reply, "read1", None) or reply.read  # type: ignore[attr-defined]
    chunks: list[bytes] = []
    held = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"error": f"{url} did not finish answering in {DEADLINE_S:g} s"}
        sock = _reply_socket(reply)
        if sock is not None:
            sock.settimeout(remaining)  # type: ignore[attr-defined]
        try:
            chunk = read(min(65536, MAX_REPLY_BYTES + 1 - held))
        except TimeoutError:
            return {"error": f"{url} did not finish answering in {DEADLINE_S:g} s"}
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        held += len(chunk)
        if held > MAX_REPLY_BYTES:
            return {"error": f"{url} answered with more than {MAX_REPLY_BYTES} bytes"}


def connect(ws_url: str, **options):  # noqa: ANN003, ANN201
    """A /drive socket, with the server's token (``A2F_TOKEN`` here too, so it is never on the command line)."""
    from argus_cortex.net import plaintext_credential_host  # noqa: PLC0415

    token = os.environ.get("A2F_TOKEN", "").strip()
    headers = None
    if token:
        parts = urllib.parse.urlsplit(ws_url)
        scheme = {"ws": "http", "wss": "https"}.get(parts.scheme.lower(), parts.scheme)
        check_url = urllib.parse.urlunsplit((scheme, parts.netloc, parts.path, parts.query, parts.fragment))
        refused = plaintext_credential_host(check_url)
        if refused is not None:
            raise ValueError(
                f"A2F_TOKEN is not sent to {refused} over plain ws: give the A2F server a wss:// address, "
                "or list the host in ARGUS_PLAIN_HTTP_KEY_HOSTS"
            )
        headers = {"Authorization": f"Bearer {token}"}  # nosemgrep: credential-plain-http
    return websockets.connect(ws_url, proxy=None, additional_headers=headers, **options)


async def stream(ws_url: str, pcm: bytes, *, fps: int = 30, chunk_ms: int = 40, realtime: bool = False) -> dict:
    """One whole stream. Returns the names, the frames and, per frame, how late it arrived."""
    async with connect(ws_url, max_size=2**22) as ws:
        await ws.send(json.dumps({"fps": fps, "sample_rate": RATE}))
        hello = json.loads(await ws.recv())
        if "error" in hello:
            return hello
        names = hello["blendshapes"]
        frames: list[list[float]] = []
        lag: list[float] = []
        start = time.monotonic()

        async def reader() -> None:
            async for raw in ws:
                message = json.loads(raw)
                if message.get("error"):
                    raise RuntimeError(f"the server failed mid-stream: {message['error']}")
                if message.get("end"):
                    return
                assert message["i"] == len(frames), f"frame {message['i']} arrived as number {len(frames)}"
                # Frame n shows the face at n / fps seconds into the audio.
                lag.append(time.monotonic() - start - len(frames) / fps)
                frames.append(message["weights"])
            raise RuntimeError(f"the server closed the stream without its end marker, after {len(frames)} frames")

        task = asyncio.create_task(reader())
        step = RATE * chunk_ms // 1000 * 4
        try:
            for offset in range(0, len(pcm), step):
                if task.done():  # the reader has failed: stop sending, it says why
                    break
                if realtime:  # a chunk exists once its last sample has been spoken
                    await asyncio.sleep(max(0.0, start + (offset + step) / 4 / RATE - time.monotonic()))
                await ws.send(pcm[offset : offset + step])
            if not task.done():
                await ws.send(json.dumps({"end": True}))
        except websockets.ConnectionClosed:
            pass  # the server closed the socket: the reader has its error, or that the end never came
        except BaseException:
            task.cancel()
            raise
        await asyncio.wait_for(task, 60)
        return {"names": names, "frames": frames, "lag": lag}


async def main(base: str, wav: str) -> int:
    ws_url = base.replace("http", "ws", 1).rstrip("/") + "/drive"
    pcm = load(wav)
    seconds = len(pcm) / 4 / RATE
    failures = 0

    def check(ok: bool, what: str) -> None:
        nonlocal failures
        failures += not ok
        print(("ok    " if ok else "FAIL  ") + what)

    status, health = get(base.rstrip("/") + "/health")
    check(status == 200 and health.get("ready") is True, f"/health is ready: {health}")
    check(get(base.rstrip("/") + "/nope")[0] == 404, "another path is 404")

    first = await stream(ws_url, pcm)
    names, frames = first["names"], first["frames"]
    expected = -(-len(pcm) // 4 * 30 // RATE)
    check(
        len(names) == 68 and names[0] == "eyeBlinkLeft" and names[52] == "tongueTipUp",
        f"{len(names)} names, skin then tongue",
    )
    check(len(frames) == expected, f"{len(frames)} frames for {seconds:.2f} s at 30 fps (expected {expected})")
    jaw = [f[names.index("jawOpen")] for f in frames]
    check(max(jaw) - min(jaw) > 0.2, f"jawOpen moves: {min(jaw):.3f} to {max(jaw):.3f}")
    check(all(0.0 <= w <= 1.5 for f in frames for w in f), "every weight is a sane number")

    again = await stream(ws_url, pcm, chunk_ms=250)
    check(again["frames"] == frames, "a second stream, chunked differently, gives the same frames")

    # A client that vanishes mid-stream must not leave its audio in the model.
    async with connect(ws_url) as ws:
        await ws.send(json.dumps({"fps": 30, "sample_rate": RATE}))
        await ws.recv()
        await ws.send(pcm[: len(pcm) // 3 // 4 * 4])
    await asyncio.sleep(0.5)
    after = await stream(ws_url, pcm)
    check(after.get("frames") == frames, "a stream after an abandoned one gives the same frames")

    # One stream at a time.
    async with connect(ws_url) as holder:
        await holder.send(json.dumps({"fps": 30, "sample_rate": RATE}))
        await holder.recv()
        second = await stream(ws_url, pcm)
        check("busy" in str(second.get("error", "")), f"a second stream is refused: {second.get('error')}")
        check(get(base.rstrip("/") + "/health")[1].get("busy") is True, "/health says busy meanwhile")
        await holder.send(json.dumps({"end": True}))
        async for _ in holder:
            pass

    wrong = await stream(ws_url, pcm[:6400], fps=0)
    check("fps" in str(wrong.get("error", "")), f"fps 0 is refused: {wrong.get('error')}")
    async with connect(ws_url) as ws:
        await ws.send(json.dumps({"fps": 30, "sample_rate": 24000}))
        reply = json.loads(await ws.recv())
        check("sample_rate" in str(reply.get("error", "")), f"24 kHz is refused: {reply.get('error')}")
    try:
        async with connect(ws_url, origin="https://example.com"):
            check(False, "a socket with an Origin header was accepted")
    except websockets.InvalidStatus as exc:
        check(exc.response.status_code == 403, "a browser's socket (Origin header) is refused with 403")

    warmed = get(base.rstrip("/") + "/health")[1].get("fps", 30)
    other = 60 if warmed != 60 else 30
    refused = await stream(ws_url, pcm[:6400], fps=other)
    check("fps" in str(refused.get("error", "")), f"fps {other} is refused: {refused.get('error')}")
    back = await stream(ws_url, pcm)
    check(back.get("frames") == frames, "a refused rate leaves the warmed frames unchanged")

    live = await stream(ws_url, pcm, realtime=True)
    lag = sorted(live["lag"])
    check(live["frames"] == frames, "fed at the speed of speech, the frames are the same")
    print(
        f"      lag behind the audio, 40 ms chunks at real time: "
        f"mean {sum(lag) / len(lag):.3f} s, median {lag[len(lag) // 2]:.3f} s, max {lag[-1]:.3f} s"
    )
    check(lag[-1] < 1.0, "no frame arrives more than a second late")

    print("FAILED" if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2])))
