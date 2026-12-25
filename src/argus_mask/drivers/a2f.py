"""The ``a2f`` driver: a client of the Audio2Face server (``a2f/`` in this repo).

The server is reached over one WebSocket per stream, ``<url>/drive``:

* client -> ``{"fps": 30, "sample_rate": 16000}`` (text)
* server -> ``{"blendshapes": [name, ...]}`` (text): the order of its weights
* client -> 16 kHz mono ``f32le`` PCM (binary), as it arrives; once more than ``MAX_AHEAD_S`` of it
  waits on frames, the client waits for frames before it sends more
* server -> ``{"i": n, "weights": [...]}`` (text), one per finished frame, in order
* client -> ``{"end": true}``; the server sends its remaining frames, then ``{"end": true}``

Names the server sends that are not ARKit's are ignored; ARKit names it does
not send stay at zero. ``GET <url>/health`` answering 200 means it can run.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.parse
import urllib.request

import numpy as np

from argus_mask.arkit import ARKIT_52, INDEX
from argus_mask.audio import DRIVER_RATE
from argus_mask.declared import A2F_INSECURE_TOKEN
from argus_mask.drivers import DriverError

HEALTH_TIMEOUT_S = 3.0
OPEN_TIMEOUT_S = 10.0
FINISH_TIMEOUT_S = 30.0
# Backpressure: once this much audio is waiting on frames, feed() waits for them before it returns,
# so a source that sends faster than real time is slowed to the model's pace instead of cut off.
# Well above the model's lookahead (a quarter second), so a paced source never waits.
MAX_AHEAD_S = 2.0
MAX_AHEAD_SAMPLES = int(MAX_AHEAD_S * DRIVER_RATE)
# A model that sends no frame for this long while audio waits has stopped, not slowed.
STALL_TIMEOUT_S = 10.0
# What a closed socket still holds is already here: this only bounds a socket that never says it is closed.
CLOSED_READ_TIMEOUT_S = 1.0


def _ws_url(base: str) -> str:
    scheme, sep, rest = base.rstrip("/").partition("://")
    if not sep:
        raise DriverError(f"ARGUS_MASK_A2F_URL {base!r} is not a URL")
    return f"{'wss' if scheme in ('https', 'wss') else 'ws'}://{rest}/drive"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer from the configured server, not a pointer to follow: it fails the probe."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201, PLR0913
        return None


class A2FSession:
    def __init__(self, ws, order: list[int | None], fps: int) -> None:  # noqa: ANN001 - websockets is optional
        self._ws = ws
        self._order = order  # position in the server's weights -> index in ARKIT_52, or None
        self._fps = fps
        self._next = 0
        self._sent = 0  # samples sent
        self._ended = False

    def _waiting(self) -> int:
        """Samples sent that no frame has covered yet (integer frame boundaries, as everywhere)."""
        return self._sent - self._next * DRIVER_RATE // self._fps

    def _frame(self, message: dict) -> np.ndarray:
        if message.get("i") != self._next:
            raise DriverError(f"a2f sent frame {message.get('i')!r}, expected {self._next}")
        raw = message.get("weights")
        if not isinstance(raw, list) or len(raw) != len(self._order):
            raise DriverError("a2f sent a frame whose weights do not match its blendshape list")
        # A weight that is not a number ("x", None, a list) would raise ValueError or TypeError below, which
        # perform() does not read as a failed stream: refuse it here as the driver error it is.
        if not all(isinstance(v, int | float) and not isinstance(v, bool) for v in raw):
            raise DriverError("a2f sent a frame with a weight that is not a number")
        self._next += 1
        out = np.zeros(len(ARKIT_52), dtype=np.float32)
        for value, index in zip(raw, self._order, strict=True):
            if index is not None:
                out[index] = value
        return np.clip(np.nan_to_num(out), 0.0, 1.0)

    def _take(self, raw: str | bytes) -> np.ndarray | None:
        try:
            message = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise DriverError("a2f sent a message that is not JSON") from exc
        if not isinstance(message, dict):
            raise DriverError("a2f sent a message that is not an object")
        if message.get("error"):
            raise DriverError(f"a2f failed: {message['error']}")
        if message.get("end"):
            self._ended = True
            return None
        return self._frame(message)

    async def _recv(self, timeout: float | None) -> np.ndarray | None:
        import websockets  # noqa: PLC0415

        try:
            raw = await asyncio.wait_for(self._ws.recv(), timeout)
        except websockets.ConnectionClosed as exc:
            raise DriverError("a2f closed the stream") from exc
        return self._take(raw)

    async def _why_closed(self) -> DriverError:
        """A send found the stream closed. The server says why before it closes, so the reason may still be unread
        behind the frames it had sent."""
        while True:
            try:
                await self._recv(CLOSED_READ_TIMEOUT_S)
            except DriverError as exc:  # the server's own error, or nothing left to read
                return exc
            except TimeoutError:
                return DriverError("a2f closed the stream")

    async def feed(self, pcm: np.ndarray) -> list[np.ndarray]:
        import websockets  # noqa: PLC0415

        try:
            await self._ws.send(pcm.astype("<f4", copy=False).tobytes())
        except websockets.ConnectionClosed as exc:
            raise await self._why_closed() from exc
        self._sent += pcm.size
        out: list[np.ndarray] = []
        while not self._ended:
            # Take what has already arrived; while too much audio waits on frames, wait for the next one.
            behind = self._waiting() > MAX_AHEAD_SAMPLES
            try:
                frame = await self._recv(STALL_TIMEOUT_S if behind else 0.001)
            except TimeoutError as exc:
                if not behind:
                    break
                raise DriverError(f"the a2f driver fell behind the audio: no frame for {STALL_TIMEOUT_S:g}s") from exc
            if frame is not None:
                out.append(frame)
        return out

    async def finish(self) -> list[np.ndarray]:
        import websockets  # noqa: PLC0415

        try:
            await self._ws.send(json.dumps({"end": True}))
        except websockets.ConnectionClosed as exc:
            raise await self._why_closed() from exc
        out: list[np.ndarray] = []
        while not self._ended:
            try:
                frame = await self._recv(FINISH_TIMEOUT_S)
            except TimeoutError as exc:
                raise DriverError(f"a2f did not finish within {FINISH_TIMEOUT_S:g}s") from exc
            if frame is not None:
                out.append(frame)
        return out

    async def close(self) -> None:
        await self._ws.close()


class A2FDriver:
    name = "a2f"

    def __init__(self, url: str, token: str = "") -> None:
        self.url = url.strip()
        self._token = token.strip()  # the server's A2F_TOKEN, sent on WS /drive; empty sends none
        self.model: str | None = None

    def _cleartext_token(self) -> str | None:
        """Why a configured token must not be sent on this URL, or None if it may.

        https (and wss) is fine. So is loopback: the token never leaves this machine. Any other http URL sends
        it across the network in clear unless ``ARGUS_MASK_A2F_INSECURE_TOKEN=1`` says the network is trusted.
        """
        if not self._token:
            return None
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme in {"https", "wss"}:
            return None
        host = (parts.hostname or "").lower()
        if host in {"localhost", "127.0.0.1", "::1"}:
            return None
        if A2F_INSECURE_TOKEN.get() == "1":
            return None
        return (
            f"ARGUS_MASK_A2F_TOKEN would be sent in clear to {self.url}: use https, or set "
            "ARGUS_MASK_A2F_INSECURE_TOKEN=1 to allow it on a trusted network"
        )

    def _health(self) -> str | None:
        if not self.url:
            return "ARGUS_MASK_A2F_URL is not set"
        try:
            # The operator's own configured service: no proxy, no redirects to follow blindly.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
            with opener.open(f"{self.url.rstrip('/')}/health", timeout=HEALTH_TIMEOUT_S) as reply:
                body = json.loads(reply.read(65536) or b"{}")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return f"the Audio2Face server at {self.url} does not answer: {exc}"
        if isinstance(body, dict):
            if isinstance(body.get("model"), str):
                self.model = body["model"]
            if body.get("ready") is False:
                return f"the Audio2Face server at {self.url} is not ready: {body.get('reason') or 'loading'}"
        return None

    async def check(self) -> str | None:
        if why := self._cleartext_token():
            return why
        if not self.url.startswith(("http://", "https://")):
            return (
                "ARGUS_MASK_A2F_URL is not set" if not self.url else f"ARGUS_MASK_A2F_URL {self.url!r} is not http(s)"
            )
        return await asyncio.to_thread(self._health)

    async def open(self, fps: int) -> A2FSession:
        try:
            import websockets  # noqa: PLC0415
        except ImportError as exc:
            raise DriverError("the a2f driver needs websockets: install argus-mask[a2f]") from exc
        if why := self._cleartext_token():
            raise DriverError(why)
        try:
            auth = {"Authorization": f"Bearer {self._token}"} if self._token else None
            ws = await websockets.connect(
                _ws_url(self.url), open_timeout=OPEN_TIMEOUT_S, max_size=2**22, proxy=None, additional_headers=auth
            )
        except (OSError, TimeoutError, websockets.WebSocketException) as exc:
            raise DriverError(f"the Audio2Face server at {self.url} does not answer: {exc}") from exc
        try:
            await ws.send(json.dumps({"fps": fps, "sample_rate": DRIVER_RATE}))
            hello = json.loads(await asyncio.wait_for(ws.recv(), OPEN_TIMEOUT_S))
            if not isinstance(hello, dict) or hello.get("error"):
                raise DriverError(
                    f"a2f refused the stream: {hello.get('error') if isinstance(hello, dict) else hello!r}"
                )
            names = hello.get("blendshapes")
            if not isinstance(names, list) or not names:
                raise DriverError("a2f did not say which blendshapes it sends")
        except (OSError, TimeoutError, ValueError, websockets.WebSocketException) as exc:
            await ws.close()
            raise DriverError(f"a2f did not open the stream: {exc}") from exc
        except BaseException:  # a DriverError, or cancelled while it opened: the socket is closed either way
            await ws.close()
            raise
        return A2FSession(ws, [INDEX.get(name) if isinstance(name, str) else None for name in names], fps)
