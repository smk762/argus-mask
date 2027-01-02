"""Clients of a running server's source socket: ``push`` a file, ``say`` some text.

Both send audio no faster than real time plus a small lead. A viewer plays on
its own audio clock and buffers what arrives early, but a source that sends a
whole clip at once would bury a slow viewer.

``say`` gets its audio from a TTS service: an ``http(s)://`` endpoint that streams
raw PCM and states the format in ``X-Sample-Rate``, ``X-Audio-Format`` and
``X-Channels`` headers (Miso TTS does), or a ``wyoming://host:port`` server (the
Wyoming protocol Home Assistant uses; agent-composer's XTTS and Miso bridges
speak it). The text goes to that service and nowhere else.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import http.client
import json
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Callable

import numpy as np
from argus_cortex.settings import Setting

from argus_mask.declared import ECHO_API_TOKEN, PLAIN_HTTP_KEY_HOSTS, TTS_CLONE_TOKEN
from argus_mask.models import AudioFormat, SourceHello
from argus_mask.performance import blocks
from argus_mask.speech import Edges, join_short, speakable, tidy_audio
from argus_mask.web import http_opener, open_http

_MAX_EVENT_PART = 16 << 20  # bytes: a Wyoming event's line, data or payload larger than this is refused
LEAD_S = 1.0  # how far ahead of real time a source may run
TTS_TIMEOUT_S = 180.0  # the first byte waits for a cold model to load
SAY_LEAD_MS = 150  # silence before a TTS utterance: the output device is awake before the first sound
SAY_TAIL_MS = 300  # silence after: the mouth closes while the sound is still live, and nothing clips the last word
SAY_PAUSE_MS = 300  # silence between sentences; a blank line in the text gets twice this
_SENTENCE_END = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][\"'\u201d\u2019)\]]))\s+(?=\S)")
_PARAGRAPH = re.compile(r"\n\s*\n")


def sentences(text: str) -> list[tuple[str, int]]:
    """*text* as sentences, each with the number of pauses to leave after it: one between sentences, two
    between paragraphs, none after the last."""
    out: list[tuple[str, int]] = []
    paragraphs = [p.strip() for p in _PARAGRAPH.split(text) if p.strip()]
    for i, paragraph in enumerate(paragraphs):
        parts = [part.strip() for part in _SENTENCE_END.split(paragraph) if part.strip()]
        for j, part in enumerate(parts):
            last_in_paragraph = j == len(parts) - 1
            out.append((part, 0 if last_in_paragraph and i == len(paragraphs) - 1 else 2 if last_in_paragraph else 1))
    return out


_FORMATS = {"pcm_f32le": "f32le", "f32le": "f32le", "pcm_s16le": "s16le", "s16le": "s16le"}


class ClientError(RuntimeError):
    """The server or the TTS service refused, or went away."""


class ReplyLost(ClientError):
    """The service was sent the request and no usable answer came back: it may have done what was asked."""


class ServiceRefused(ClientError):
    """An HTTP TTS service answered with an error *status*."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def _split_base(base: str) -> tuple[bool, str]:
    """(TLS or not, host and path) of a server's base URL: http(s):// or ws(s)://, in any case; anything else
    (``file://`` included) is refused before it reaches a socket or urllib."""
    scheme, sep, rest = base.rstrip("/").partition("://")
    if not sep:
        raise ClientError(f"{base!r} is not a URL")
    secure = {"http": False, "ws": False, "https": True, "wss": True}.get(scheme.lower())
    if secure is None:
        raise ClientError(f"{base!r} is not an http(s):// or ws(s):// URL")
    return secure, rest


def _session_url(base: str, face_id: str, end: str) -> str:
    secure, rest = _split_base(base)
    return f"{'wss' if secure else 'ws'}://{rest}/session/{face_id}/{end}"


def server_http_url(base: str) -> str:
    """The server's HTTP base for *base*, as its sockets are found: ws(s):// becomes http(s)://."""
    secure, rest = _split_base(base)
    return f"{'https' if secure else 'http'}://{rest}"


def source_url(base: str, face_id: str) -> str:
    return _session_url(base, face_id, "source")


def view_url(base: str, face_id: str) -> str:
    return _session_url(base, face_id, "view")


def _frame_bytes(fmt: AudioFormat) -> int:
    """Bytes in one sample of every channel."""
    return (4 if fmt.format == "f32le" else 2) * fmt.channels


async def _reply(ws, expect: str) -> dict:  # noqa: ANN001 - websockets is optional
    import websockets  # noqa: PLC0415

    try:
        while True:
            raw = await ws.recv()
            if isinstance(raw, bytes):
                continue
            message = json.loads(raw)
            if message.get("type") == "error":
                raise ClientError(message.get("detail") or "the server refused")
            if message.get("type") == expect:
                return message
    except websockets.ConnectionClosed as exc:
        raise _closed(exc) from exc


def _closed(exc) -> ClientError:  # noqa: ANN001 - websockets.ConnectionClosed; websockets is optional
    """A socket the server closed, as the error to show: its reason (a refused face says which), else the code."""
    return ClientError(f"the server closed the socket: {exc.reason or exc.code}")


async def send(
    base: str,
    face_id: str,
    fmt: AudioFormat,
    chunks: AsyncIterator[bytes],
    *,
    seed: int = 0,
    disclose: bool = False,
    require_screen: bool = False,
    on_ready: Callable[[dict], None] | None = None,
) -> dict:
    """Stream *chunks* of PCM in *fmt* to a face. Returns the server's closing ``done`` message.

    *disclose*: the voice is a real, consenting person's, so viewers show the disclosure label while it plays.
    *require_screen*: refuse unless a screen watching the face can be heard, the same rule as ``POST /push``.
    """
    try:
        import websockets  # noqa: PLC0415
    except ImportError as exc:
        raise ClientError("push and say need websockets: install argus-mask[cli]") from exc
    frame_bytes = _frame_bytes(fmt)
    try:
        async with websockets.connect(source_url(base, face_id), max_size=2**22, proxy=None) as ws:
            await ws.send(
                SourceHello(
                    **fmt.model_dump(), seed=seed, disclose=disclose, require_screen=require_screen
                ).model_dump_json()
            )
            ready = await _reply(ws, "ready")
            if on_ready:
                on_ready(ready)
            # The clock starts at the first chunk, not at "ready": a source whose first chunk is slow
            # to come (a TTS model) must not then dump the rest at once to "catch up".
            started: float | None = None
            sent_s = 0.0
            async for chunk in chunks:
                if started is None:
                    started = time.monotonic()
                await ws.send(chunk)
                sent_s += len(chunk) / frame_bytes / fmt.sample_rate
                ahead = sent_s - (time.monotonic() - started) - LEAD_S
                if ahead > 0:
                    await asyncio.sleep(ahead)
            await ws.send(json.dumps({"type": "end"}))
            return await _reply(ws, "done")
    except websockets.ConnectionClosed as exc:
        # The server may close before it reads a word (a face it does not have: it refuses at once, so the hello's
        # own send can fail) or mid-stream (its driver failed): either way, say why, as _reply does.
        raise _closed(exc) from exc
    except (OSError, websockets.InvalidURI, websockets.InvalidHandshake) as exc:
        raise ClientError(f"cannot reach {base}: {exc}") from exc


async def push(
    base: str,
    face_id: str,
    mono: np.ndarray,
    sample_rate: int,
    *,
    seed: int = 0,
    on_ready: Callable[[dict], None] | None = None,
) -> dict:
    """Play mono float32 audio into a face, in real time."""

    async def chunks() -> AsyncIterator[bytes]:
        for block in blocks(mono, sample_rate):
            yield block.astype("<f4", copy=False).tobytes()

    return await send(base, face_id, AudioFormat(sample_rate=sample_rate), chunks(), seed=seed, on_ready=on_ready)


class TtsReply:
    """An open TTS response: the HTTP response to read PCM from, and the socket under it.

    Kept together so a cancelled ``say`` can cut the socket from another thread:
    closing a response does not wake a thread blocked in a read, a shutdown does.
    The socket is the one the request went out on: a reply that closes the connection
    (``Connection: close``, HTTP/1.0, a body with no length) leaves ``connection.sock``
    ``None`` and the socket owned by the response.
    """

    def __init__(
        self,
        connection: http.client.HTTPConnection,
        response: http.client.HTTPResponse,
        fmt: AudioFormat,
        sock: socket.socket | None = None,
    ) -> None:
        self.connection = connection
        self.response = response
        self.fmt = fmt
        self.sock = sock if sock is not None else connection.sock

    def read(self, n: int = -1) -> bytes:
        return self.response.read() if n < 0 else self.response.read1(n)

    def cut(self) -> None:
        """Stop a read in progress, from any thread."""
        sock = self.sock
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        self.close()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.response.close()
        with contextlib.suppress(OSError):
            self.connection.close()


class WyomingReply:
    """A Wyoming TTS server's answer to one ``synthesize``: PCM from its ``audio-chunk`` events.

    The protocol is one JSON line per event, each optionally followed by that many
    bytes of payload. ``audio-start`` carries the format, ``audio-chunk`` the
    samples, ``audio-stop`` the end. Same reading interface as :class:`TtsReply`.
    """

    def __init__(self, sock: socket.socket, fmt: AudioFormat, buffer: bytes) -> None:
        self.sock = sock
        self.fmt = fmt
        self._buffer = buffer  # bytes received past the last event parsed
        self._pcm = b""  # samples received and not yet read
        self._stopped = False

    @staticmethod
    def send(sock: socket.socket, kind: str, data: dict | None = None) -> None:
        head: dict = {"type": kind}
        if data is not None:
            head["data"] = data
        sock.sendall(json.dumps(head).encode() + b"\n")

    @staticmethod
    def receive(
        sock: socket.socket, buffer: bytes, deadline: float | None = None
    ) -> tuple[tuple[str, dict, bytes] | None, bytes]:
        """The next ``(type, data, payload)`` event, or ``None`` at end of stream; and the bytes left over.

        Past *deadline* (``time.monotonic()``), a read raises ``TimeoutError``. The socket's own timeout is
        put back after, so a deadline never outlives the call into later reads.
        """
        if deadline is None:
            return WyomingReply._receive(sock, buffer, None)
        before = sock.gettimeout()
        try:
            return WyomingReply._receive(sock, buffer, deadline)
        finally:
            sock.settimeout(before)

    @staticmethod
    def _receive(
        sock: socket.socket, buffer: bytes, deadline: float | None
    ) -> tuple[tuple[str, dict, bytes] | None, bytes]:
        def recv() -> bytes:
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("timed out")
                sock.settimeout(left)
            return sock.recv(65536)

        while b"\n" not in buffer:
            if len(buffer) > _MAX_EVENT_PART:
                raise ClientError("the Wyoming server sent an event line too long to be one")
            more = recv()
            if not more:
                return None, buffer
            buffer += more
        line, _, buffer = buffer.partition(b"\n")
        try:
            head = json.loads(line)
            data_length = int(head.get("data_length") or 0)
            payload_length = int(head.get("payload_length") or 0)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ClientError("the Wyoming server sent a line that is not an event") from exc
        if not (0 <= data_length <= _MAX_EVENT_PART and 0 <= payload_length <= _MAX_EVENT_PART):
            raise ClientError(
                f"the Wyoming server sent an event length this will not take ({data_length}, {payload_length})"
            )
        while len(buffer) < data_length + payload_length:
            more = recv()
            if not more:
                raise ClientError("the Wyoming server closed mid-event")
            buffer += more
        try:
            data = json.loads(buffer[:data_length]) if data_length else head.get("data") or {}
        except ValueError as exc:  # UnicodeDecodeError is one
            raise ClientError("the Wyoming server sent malformed event data") from exc
        payload = buffer[data_length : data_length + payload_length]
        return (str(head.get("type")), data if isinstance(data, dict) else {}, payload), buffer[
            data_length + payload_length :
        ]

    def _fill(self) -> bool:
        """Take the next event into the sample buffer. False once the audio has stopped."""
        if self._stopped:
            return False
        event, self._buffer = self.receive(self.sock, self._buffer)
        if event is None:  # only audio-stop ends the audio: a close before it is speech cut short
            self._stopped = True
            raise ClientError(
                "the Wyoming server closed before audio-stop: the speech was cut short; check the TTS service's log"
            )
        kind, data, payload = event
        if kind == "audio-chunk":
            self._pcm += payload
        elif kind == "audio-stop":
            self._stopped = True
            return False
        elif kind == "error":
            raise ClientError(f"the Wyoming server failed: {data.get('text') or data.get('code') or data}")
        return True

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            while self._fill():
                pass
            out, self._pcm = self._pcm, b""
            return out
        while not self._pcm and self._fill():
            pass
        out, self._pcm = self._pcm[:n], self._pcm[n:]
        return out

    def cut(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.close()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.close()


def open_wyoming(tts_url: str, body: dict) -> WyomingReply:
    """Ask a Wyoming TTS server for *body*'s speech; the reply once its ``audio-start`` has arrived."""
    try:
        parts = urllib.parse.urlsplit(tts_url)
        port = parts.port
    except ValueError as exc:
        raise ClientError(f"{tts_url!r}: a Wyoming URL is wyoming://host:port") from exc
    if not parts.hostname or not port:
        raise ClientError(f"{tts_url!r}: a Wyoming URL is wyoming://host:port")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ClientError("nothing to say")
    # Wyoming's synthesize event: text, and a voice {name, language, speaker}. Any other -p field (a
    # temperature, say) goes beside the text in the event's data: a server that does not know it ignores
    # it, and a bridge to an engine that takes it can pass it on.
    data: dict = {"text": text}
    voice = {k: v for k, v in body.items() if k in ("name", "language", "speaker") or k == "voice"}
    if "voice" in voice:
        voice["name"] = str(voice.pop("voice"))
    if voice:
        data["voice"] = voice
    data |= {k: v for k, v in body.items() if k not in ("text", "voice", "name", "language", "speaker")}
    try:
        sock = socket.create_connection((parts.hostname, port), timeout=TTS_TIMEOUT_S)
    except OSError as exc:
        raise ClientError(f"the Wyoming server at {tts_url} does not answer: {exc}") from exc
    try:
        WyomingReply.send(sock, "synthesize", data)
        buffer = b""
        while True:
            event, buffer = WyomingReply.receive(sock, buffer)
            if event is None:
                raise ClientError(f"the Wyoming server at {tts_url} closed without sending audio")
            kind, info, _ = event
            if kind == "error":
                raise ClientError(f"the Wyoming server failed: {info.get('text') or info.get('code') or info}")
            if kind == "audio-start":
                break
        try:
            width = int(info.get("width") or 0)
            channels, rate = int(info.get("channels") or 1), int(info.get("rate") or 0)
            if width != 2:
                raise ClientError(f"the Wyoming server sends {width * 8}-bit samples; only 16-bit is understood")
            fmt = AudioFormat(sample_rate=rate, channels=channels, format="s16le")
        except (ValueError, TypeError) as exc:
            raise ClientError(f"the Wyoming server declared an audio format this cannot use: {info}") from exc
    except TimeoutError as exc:
        sock.close()
        raise ClientError(
            f"the Wyoming server at {tts_url} sent nothing for {TTS_TIMEOUT_S:g}s. A cold model takes a minute or two to load; "
            "longer than that, the service is stuck."
        ) from exc
    except BaseException:
        sock.close()
        raise
    return WyomingReply(sock, fmt, buffer)


VOICES_TIMEOUT_S = 5.0  # for the whole describe, not each read
# A TTS that unloads its model when idle (argus-echo's XTTS) answers 503 while it loads again, and the
# ask itself starts the load: it is asked again for this long before the list is given up on.
VOICES_LOADING_WAIT_S = 30.0
VOICES_LOADING_POLL_S = 1.0


def http_base(tts_url: str) -> str | None:
    """The root of an HTTP service with the ``/synthesise`` contract, from its synthesis URL; None for anything else."""
    try:
        parts = urllib.parse.urlsplit(tts_url)
    except ValueError:  # an unbalanced IPv6 bracket, say
        return None
    if parts.scheme not in ("http", "https"):  # urllib also opens file:, ftp: and data:
        return None
    # agent-composer's rag-chat adds /synthesise/pcm (raw PCM) beside /stream
    match = re.search(r"/synthesi[sz]e(/stream|/pcm)?/?$", parts.path)
    if match is None:
        return None
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path[: match.start()], "", ""))


def _read_reply(reply, limit: int, seconds: float) -> bytes:  # noqa: ANN001 - an HTTPResponse
    """A reply's whole body, or ValueError when it is over *limit* bytes or still coming after *seconds*: the socket's
    own timeout bounds each read, not a service that trickles or floods its answer."""
    deadline = time.monotonic() + seconds
    read = getattr(reply, "read1", reply.read)  # read1 returns what has arrived, so the clock is looked at in between
    body = bytearray()
    while block := read(1 << 16):
        body += block
        if len(body) > limit:
            raise ValueError(f"the reply is over {limit} bytes")
        if time.monotonic() > deadline:
            raise ValueError(f"the reply was not over within {seconds:g} s")
    return bytes(body)


def _get_json(base: str, path: str, deadline: float | None = None) -> dict | None:
    """A TTS service's JSON object at *path*, or None when it gives none. With a *deadline* (``time.monotonic``), a 503
    is "still loading": it is asked again until then, and after that :class:`ClientError` says so."""
    while True:
        try:
            with open_http(base + path, timeout=VOICES_TIMEOUT_S) as reply:
                body = json.loads(_read_reply(reply, MAX_REPLY_BYTES, VOICES_TIMEOUT_S))
                return body if isinstance(body, dict) else None
        except urllib.error.HTTPError as exc:
            if exc.code != 503 or deadline is None:
                return None
            if time.monotonic() + VOICES_LOADING_POLL_S > deadline:
                raise ClientError(f"the TTS service at {base} is still loading: try again shortly") from exc
            time.sleep(VOICES_LOADING_POLL_S)
        except (OSError, ValueError, http.client.HTTPException):  # a garbled reply is no answer, not a crash
            return None


def tts_health(tts_url: str, *, wait: bool = False) -> dict | None:
    """What an HTTP ``/synthesise`` service says in its ``/health``, or None when it is not that contract or does not
    answer. Read for labels and for whether it is hosted (None: not known, so no recording is sent to it), never as a
    check that it works. With *wait*, a service still loading its model (a 503, as argus-echo's engines answer) is
    asked again for up to ``VOICES_LOADING_WAIT_S``, then :class:`ClientError` says it is still loading."""
    base = http_base(tts_url)
    if base is None:
        return None
    return _get_json(base, "/health", time.monotonic() + VOICES_LOADING_WAIT_S if wait else None)


def tts_engine(tts_url: str, health: dict | None = None) -> str | None:
    """The engine an HTTP ``/synthesise`` service names in its ``/health`` (``miso``, ``xtts-v2``, ``grok``), or None
    when it names none, is not that contract, or does not answer: a label for its voices, never a check."""
    body = tts_health(tts_url) if health is None else health
    engine = body.get("engine") if isinstance(body, dict) else None
    return str(engine)[:40] if isinstance(engine, str) and engine.strip() else None


def tts_hosted(health: dict | None) -> bool:
    """Whether a service's ``/health`` says it relays to someone else's servers (argus-echo's grok engine: ``hosted:
    true``, ``device: remote``): what it is sent leaves this network, and its use is billed."""
    return isinstance(health, dict) and (health.get("hosted") is True or health.get("device") == "remote")


CLONE_TIMEOUT_S = 300.0  # a cold model loads before it clones


MAX_REPLY_BYTES = 4 << 20  # a clone or a delete answers with a little JSON; more than this is not that contract


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _effective_port(parts: urllib.parse.SplitResult) -> int | None:
    """The port *parts* reaches (its scheme's default when none is written), or None when it is not a port."""
    try:
        port = parts.port
    except ValueError:
        return None
    if port == 0:
        return None
    return port if port is not None else _DEFAULT_PORTS.get(parts.scheme)


class _SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to http(s) on the host and port asked: urllib's own follows to any host and scheme it
    opens (ftp: too), carrying the caller's headers, and any credential in them, along. Another port on the same
    host is another service, so it is refused too; the one move between ports is plain http's default to https's."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201, PLR0913 - urllib's
        asked, told = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        downgraded = asked.scheme == "https" and told.scheme != "https"  # a bearer would cross in cleartext
        ports = (_effective_port(asked), _effective_port(told))
        same_port = ports[0] is not None and (ports[0] == ports[1] or ports == (80, 443))
        if told.scheme not in ("http", "https") or told.hostname != asked.hostname or downgraded or not same_port:
            raise ClientError(
                f"the TTS service at {req.full_url} redirected to {newurl}, another host, port or scheme, which is "
                "not followed: give the TTS service's own address"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = http_opener(_SameHostRedirects())


def _http_call(method: str, url: str, body: bytes | None, headers: dict, timeout: float) -> dict:
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):  # urllib also opens file:, ftp: and data:
        raise ClientError(f"{url!r} is not an http(s) URL: give the TTS service's http(s) address")
    try:
        with open_http(url, data=body, method=method, headers=headers, timeout=timeout, opener=_OPENER) as reply:
            data = reply.read(MAX_REPLY_BYTES + 1)
        if len(data) > MAX_REPLY_BYTES:
            raise ClientError(
                f"the TTS service at {url} answered with more than {MAX_REPLY_BYTES >> 20} MiB, not the JSON it should: "
                "check that the address is the TTS service's"
            )
    except urllib.error.HTTPError as exc:
        detail = exc.read(500).decode("utf-8", "replace")  # bounded: a refusal's body is a line, never the reply
        try:
            parsed = json.loads(detail)
            detail = str(parsed.get("error") or parsed.get("detail") or detail) if isinstance(parsed, dict) else detail
        except ValueError:
            pass
        raise ServiceRefused(f"the TTS service answered {exc.code}: {detail}", exc.code) from exc
    except urllib.error.URLError as exc:  # urllib's own wrapper: the request never went out whole
        raise ClientError(f"the TTS service at {url} does not answer: {exc}") from exc
    except (OSError, http.client.HTTPException) as exc:  # a timeout or a dropped connection, after it was sent
        raise ReplyLost(f"the TTS service at {url} does not answer: {exc}") from exc
    try:
        parsed = json.loads(data or b"{}")
    except ValueError as exc:
        raise ReplyLost("the TTS service sent something that is not JSON") from exc
    return parsed if isinstance(parsed, dict) else {}


CLONE_TOKEN_VAR = TTS_CLONE_TOKEN.name
API_TOKEN_VAR = ECHO_API_TOKEN.name
PLAIN_HTTP_KEY_HOSTS_VAR = PLAIN_HTTP_KEY_HOSTS.name


def _clone_auth(base: str) -> dict[str, str]:
    """The bearer header for a TTS service's clone routes: ``ARGUS_MASK_TTS_CLONE_TOKEN`` (the environment, or the
    suite file), or nothing when it is unset.

    argus-echo closes ``/clone-voice`` and ``DELETE /clones/<id>`` to anything but a named consumer's token (its
    ``ECHO_CLONE_TOKENS``, ``argus-mask:<token>``)."""
    return _bearer(TTS_CLONE_TOKEN, base)


def _bearer(setting: Setting, base: str) -> dict[str, str]:
    """The bearer header holding the token *setting* names, or nothing when it is unset. A token never goes over
    plain http to a host nobody allowed: that is a :class:`ClientError` before anything is sent."""
    from argus_cortex.net import plaintext_credential_host  # noqa: PLC0415

    token = setting.get()
    if not token:
        return {}
    refused = plaintext_credential_host(base)
    if refused is not None:
        raise ClientError(
            f"{setting.name} is not sent to {refused} over plain http: give the TTS service an https:// address, "
            f"or list the host in {PLAIN_HTTP_KEY_HOSTS_VAR}"
        )
    return {"Authorization": f"Bearer {token}"}


def _configured_service(base: str) -> bool:
    """Whether *base* is one of this install's own TTS services (``ARGUS_MASK_TTS_URL``, ``ARGUS_MASK_TTS_SERVICES``
    and the suite's engines), not one a page or a command line named."""
    from argus_mask.config import ConfigError, _tts_services, _tts_url  # noqa: PLC0415

    try:
        return base in {http_base(url) for url in (_tts_url(), *_tts_services())}
    except ConfigError:
        return False


def _consumer_token_only(base: str) -> bool:
    """Whether *base* is the suite's Grok engine (``ARGUS_GROK_URL``): each character is billed, so echo speaks there
    only for a named consumer, in a built-in voice too, and refuses ``ECHO_API_TOKEN``."""
    from argus_mask.config import TTS_EXTRA_PEERS, TTS_STREAM_PATH, ConfigError, _peer  # noqa: PLC0415

    try:
        return base in {http_base(f"{url}{TTS_STREAM_PATH}") for p in TTS_EXTRA_PEERS if (url := _peer(p, None))}
    except ConfigError:
        return False


def _speech_auth(tts_url: str, body: dict) -> tuple[dict[str, str], str]:
    """The bearer header for speech, and why a token was held back ("" if none was).

    argus-echo speaks in an owned clone's voice only for its owner (to anyone else the clone is missing), so a stored
    clone carries the clone token, which echo takes as a caller's too. Other speech, and a clone when that token is
    unset, carries ``ECHO_API_TOKEN``, which echo requires off loopback: only to a service this install configures,
    because the editor's page may name any other. The suite's Grok engine takes only the clone token, whatever the
    voice. A service that is not echo's contract (agent-composer's
    ``/synthesise/pcm`` reads a bearer as its own user's key) gets no token. Where a token may not go, the request is
    made without it, and the service refuses it itself if it needs one."""
    base = http_base(tts_url)
    if base is None or urllib.parse.urlsplit(tts_url).path.rstrip("/").endswith("/pcm"):
        return {}, ""
    try:
        consumer_only = _consumer_token_only(base)
        if (consumer_only or body.get("voice_clone_id")) and (auth := _clone_auth(base)):
            return auth, ""
        if consumer_only:
            return {}, f"Grok speaks only for a named consumer: set {CLONE_TOKEN_VAR}"
        if not ECHO_API_TOKEN.get():
            return {}, ""
        if not _configured_service(base):
            return {}, f"{API_TOKEN_VAR} is sent only to a TTS service in argus-mask's own settings"
        return _bearer(ECHO_API_TOKEN, base), ""
    except ClientError as exc:
        return {}, str(exc)


def _clone_call(method: str, url: str, body: bytes | None, headers: dict, timeout: float, base: str) -> dict:
    """:func:`_http_call` on a clone route, with mask's clone token. A 401 says whose token was refused: the
    service's own answer reads as if the person at the page had to sign in."""
    try:
        return _http_call(method, url, body, {**headers, **_clone_auth(base)}, timeout)
    except ServiceRefused as exc:
        if exc.status != 401:
            raise
        raise ServiceRefused(
            f"the TTS service refused argus-mask's clone token (401): set {CLONE_TOKEN_VAR} to the token the service "
            "lists for argus-mask (argus-echo's ECHO_CLONE_TOKENS)",
            401,
        ) from exc


def clone_voice(tts_url: str, voice_id: str, name: str, clips: list[tuple[str, bytes]], transcript: str) -> dict:
    """Store a voice on an HTTP TTS service with the ``/synthesise`` contract: ``POST …/clone-voice``.

    *clips* are (file name, WAV bytes), in order; *transcript* is what they say, in the same order.
    Miso standardises each clip (24 kHz mono, trimmed, loudness), joins them and keeps the first 20 s.
    """
    base = http_base(tts_url)
    if base is None:
        raise ClientError("making a voice needs an HTTP TTS service with the /synthesise contract (Miso)")
    # Random, so no field (a transcript, a name) can know it and close its part early to forge another.
    boundary = "argus-mask-" + secrets.token_hex(12)
    parts: list[bytes] = []

    def field(name_: str, value: str) -> None:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name_}"\r\n\r\n{value}\r\n'.encode())

    for filename, data in clips:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "clip.wav"
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="{safe}"\r\n'
            "Content-Type: audio/wav\r\n\r\n".encode()
            + data
            + b"\r\n"
        )
    field("reference_text", transcript)
    field("companion_id", voice_id)
    field("voice_name", name)
    parts.append(f"--{boundary}--\r\n".encode())
    return _clone_call(
        "POST",
        base + "/clone-voice",
        b"".join(parts),
        {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        CLONE_TIMEOUT_S,
        base,
    )


def delete_voice(tts_url: str, voice_id: str) -> dict:
    """Remove a stored voice from an HTTP TTS service: ``DELETE …/clones/<id>``."""
    base = http_base(tts_url)
    if base is None:
        raise ClientError("an HTTP TTS service with the /synthesise contract is needed")
    if voice_id.strip() in ("", ".", ".."):  # "/clones/" (or a path that resolves to it) is every clone, not one
        raise ClientError(f"no voice to delete ({voice_id!r}): give the stored voice's id")
    url = f"{base}/clones/{urllib.parse.quote(voice_id, safe='')}"
    return _clone_call("DELETE", url, None, {}, VOICES_TIMEOUT_S, base)


def clone_listed(tts_url: str, voice_id: str) -> bool | None:
    """Whether an HTTP TTS service's own list (``GET …/clones``) holds the stored voice *voice_id*. None when it
    gives no such list (not the ``/synthesise`` contract, no ``/clones``, or an answer that is not one): then nothing
    can be told, and that is not "gone". :class:`ClientError` while the service is still loading."""
    base = http_base(tts_url)
    if base is None:
        return None
    answer = _get_json(base, "/clones", time.monotonic() + VOICES_LOADING_WAIT_S)
    clones = answer.get("clones") if answer is not None else None
    if not isinstance(clones, list):
        return None
    return any(isinstance(c, dict) and c.get("companion_id") == voice_id for c in clones)


def _http_voices(tts_url: str) -> list[dict] | None:
    """Voices from an HTTP service with the ``/synthesise`` contract (Miso, agent-composer's TTS servers).

    Beside ``POST …/synthesise[/stream]`` they answer ``GET …/speakers`` (built-in speakers, by id) and
    ``GET …/clones`` (stored clones). Named as the Wyoming bridge names them, and as ``voiced`` maps
    them back: a numbered speaker by its id, a named one (XTTS's studio speakers) as ``speaker:<id>``,
    a clone as ``clone:<id>``. None if the service answers neither.

    A 503 is "not ready yet", not "no voices": the service is asked again for up to
    ``VOICES_LOADING_WAIT_S``, then :class:`ClientError` says it is still loading. Reading it as an
    empty answer listed a loading XTTS with no speakers at all.
    """
    base = http_base(tts_url)
    if base is None:
        return None  # not the /synthesise contract: no known place to ask
    # Each ask has its own wait: what /speakers used of its budget is not taken from /clones.
    speakers = _get_json(base, "/speakers", time.monotonic() + VOICES_LOADING_WAIT_S)
    clones = _get_json(base, "/clones", time.monotonic() + VOICES_LOADING_WAIT_S)
    if speakers is None and clones is None:
        return None
    voices = []
    for s in (speakers or {}).get("speakers") or []:
        if isinstance(s, dict) and s.get("id") is not None:
            sid = str(s["id"])
            voices.append(
                {
                    "name": sid if sid.isdigit() else f"speaker:{sid}",
                    # Grok's ids are lowercase (eve); its display_name is the name people know (Eve)
                    "description": str(s.get("display_name") or s.get("name") or ""),
                    "languages": [str(x) for x in s.get("languages") or []],
                    "speakers": [],
                }
            )
    for c in (clones or {}).get("clones") or []:
        if isinstance(c, dict) and c.get("companion_id"):
            voices.append(
                {
                    "name": f"clone:{c['companion_id']}",
                    "description": str(c.get("name") or ""),
                    "languages": [],
                    "speakers": [],
                }
            )
    return voices


def tts_voices(tts_url: str) -> list[dict] | None:
    """The voices a TTS service offers, or None if it does not say.

    A Wyoming server answers ``describe`` with ``info``: each TTS program's voices, with their
    languages and, for multi-speaker models, their speakers. An HTTP service with the
    ``/synthesise`` contract lists its speakers and clones (:func:`_http_voices`). Flattened to
    ``[{"name", "description", "languages", "speakers": [names]}]``.
    """
    if tts_url.startswith(("http://", "https://")):
        return _http_voices(tts_url)
    if not tts_url.startswith("wyoming://"):
        return None
    try:
        parts = urllib.parse.urlsplit(tts_url)
        port = parts.port
    except ValueError as exc:
        raise ClientError(f"{tts_url!r}: a Wyoming URL is wyoming://host:port") from exc
    if not parts.hostname or not port:
        raise ClientError(f"{tts_url!r}: a Wyoming URL is wyoming://host:port")
    try:
        with socket.create_connection((parts.hostname, port), timeout=VOICES_TIMEOUT_S) as sock:
            WyomingReply.send(sock, "describe")
            buffer = b""
            deadline = time.monotonic() + VOICES_TIMEOUT_S
            while True:
                event, buffer = WyomingReply.receive(sock, buffer, deadline)
                if event is None:
                    raise ClientError(f"the Wyoming server at {tts_url} closed without describing itself")
                if event[0] == "info":
                    info = event[1]
                    break
    except OSError as exc:
        raise ClientError(f"the Wyoming server at {tts_url} does not answer: {exc}") from exc
    except ValueError as exc:  # an event's data that is not JSON
        raise ClientError(f"the Wyoming server at {tts_url} sent an event that is not JSON") from exc
    voices = []
    programs = info.get("tts")
    for program in programs if isinstance(programs, list) else []:
        for v in (program.get("voices") if isinstance(program, dict) else None) or []:
            if not isinstance(v, dict) or not v.get("name"):
                continue
            voices.append(
                {
                    "name": str(v["name"]),
                    "description": str(v.get("description") or ""),
                    "languages": [str(x) for x in v.get("languages") or []],
                    "speakers": [
                        str(s.get("name")) for s in v.get("speakers") or [] if isinstance(s, dict) and s.get("name")
                    ],
                }
            )
    return voices


def voiced(body: dict, voice: str, tts_url: str) -> dict:
    """*body* with *voice* as its voice, unless it already names one.

    A Wyoming server takes a voice name as it is. The HTTP contract has two fields: ``speaker``
    for one of the service's own speakers (Miso numbers them; Qwen3-TTS's CustomVoice names
    them) and ``voice_clone_id`` for a stored clone. A number, or a name with the ``speaker:``
    prefix, goes to the first; any other name to the second, with the ``clone:`` prefix
    agent-composer's bridges use dropped, so the same name works on both. On Wyoming,
    ``speaker:<name>`` picks that speaker of the server's default voice.
    """
    if not voice:
        return body
    wyoming = tts_url.startswith("wyoming://")
    # A Wyoming voice is {name, speaker}: a speaker picks one of the named voice's speakers, so only a
    # name in the request stands instead of --voice. Over HTTP a speaker is itself the voice.
    named = ("voice", "name") if wyoming else ("voice", "name", "speaker", "voice_clone_id")
    if any(k in body for k in named):
        return body
    body = dict(body)
    if voice.startswith("speaker:"):
        if not wyoming or "speaker" not in body:
            body["speaker"] = voice.removeprefix("speaker:")
    elif wyoming:
        body["voice"] = voice
    elif voice.isdigit():
        body["speaker"] = voice
    else:
        body["voice_clone_id"] = voice.removeprefix("clone:")
    return body


def open_tts(tts_url: str, body: dict) -> TtsReply | WyomingReply:
    """Ask the TTS service at *tts_url* for *body*'s speech; the reply, with the audio format it declared."""
    if tts_url.startswith("wyoming://"):
        return open_wyoming(tts_url, body)
    if not tts_url.startswith(("http://", "https://")):
        raise ClientError(
            "ARGUS_MASK_TTS_URL is not set"
            if not tts_url
            else f"ARGUS_MASK_TTS_URL {tts_url!r} is not http(s):// or wyoming://"
        )
    try:
        parts = urllib.parse.urlsplit(tts_url)
        port = parts.port
    except ValueError as exc:
        raise ClientError(f"ARGUS_MASK_TTS_URL {tts_url!r} is not a URL: {exc}") from exc
    auth, held_back = _speech_auth(tts_url, body)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = kind(parts.hostname or "", port, timeout=TTS_TIMEOUT_S)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        # One stream per connection. Without "Connection: close" a keep-alive server waits for the next
        # request on the same socket while the client waits for more body, and both sit there.
        connection.request(
            "POST",
            path,
            body=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Connection": "close", **auth},
        )
        sock = connection.sock  # getresponse() hands it to the response, and drops it here, when the reply closes
        response = connection.getresponse()
    except TimeoutError as exc:
        connection.close()
        raise ClientError(
            f"the TTS service at {tts_url} sent nothing for {TTS_TIMEOUT_S:g}s. A cold model takes a minute or two to load; "
            "longer than that, the service is stuck."
        ) from exc
    except (OSError, http.client.HTTPException) as exc:
        connection.close()
        raise ClientError(f"the TTS service at {tts_url} does not answer: {exc}") from exc
    if response.status != 200:
        try:
            detail = response.read(300).decode(errors="replace")
        except (OSError, http.client.HTTPException):
            detail = ""  # the status is the answer; a body that does not arrive adds nothing
        finally:
            response.close()
            connection.close()
        if held_back:
            detail = f"{detail} ({held_back})"
        raise ServiceRefused(f"the TTS service answered {response.status}: {detail}", response.status)
    declared = (response.getheader("X-Audio-Format") or "").lower()
    try:
        fmt = AudioFormat(
            sample_rate=int(response.getheader("X-Sample-Rate") or 0),
            channels=int(response.getheader("X-Channels") or 1),
            format=_FORMATS[declared],  # type: ignore[arg-type]
        )
    except (KeyError, ValueError) as exc:
        response.close()  # the socket is the response's now: closing only the connection leaves it open
        connection.close()
        raise ClientError(
            "the TTS service did not state a PCM format this understands "
            f"(X-Sample-Rate={response.getheader('X-Sample-Rate')!r}, X-Audio-Format={declared!r})"
        ) from exc
    return TtsReply(connection, response, fmt, sock)


async def say(
    base: str,
    face_id: str,
    tts_url: str,
    body: dict,
    *,
    seed: int = 0,
    stream: bool = False,
    pause_ms: int = SAY_PAUSE_MS,
    tidy: bool = True,
    context: bool = False,
    disclose: bool = False,
    on_ready: Callable[[dict], None] | None = None,
    on_audio: Callable[[float], None] | None = None,
    on_wait: Callable[[], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict:
    """Ask the TTS service for *body*'s speech and play it into a face.

    The text is sent one sentence at a time, with *pause_ms* of silence between sentences
    (twice that between paragraphs): TTS models run sentences into each other, and a short
    request wanders less than a long one. *pause_ms* 0 sends the text whole.

    *context* sends each sentence with the one before it, text and audio as the service returned it, for a
    CSM-style model (Miso) to carry on from; see `_Carry`. Off by default: with Miso and a cloned voice,
    chaining generated audio as context made pitch drift up and loudness sink sentence after sentence.

    *tidy* (the default) is what `argus_mask.speech` does: numbers and times go as words, a
    sentence of a few words goes with the next, and each sentence comes back with soft
    edges and, unless streamed, at the same speech level as the others. Off, the text goes
    as written and the audio as it came.

    By default the whole utterance is fetched first and then pushed in real time: a
    TTS model slower than real time (Miso TTS 8B runs at about a quarter of real
    time on an RTX 3090) would otherwise stall the face mid-sentence. *stream*
    forwards the audio as it is generated, for a service that is faster than real
    time. *on_wait* is called once the first request is out and the wait for audio
    begins; *on_progress* before each sentence with its index and the count;
    *on_audio* is told the utterance's length in seconds once it is known.

    *disclose*: the voice is a real, consenting person's (see :func:`argus_mask.consent.voice_disclosed`).

    Cancelling this (Ctrl-C in the CLI) cuts the TTS socket, so the thread reading
    it ends at once instead of holding the process open until the service gives up.
    """
    if not stream:
        # Fetch everything before the face is claimed: the service answers its headers at once and
        # then generates for as long as it takes, and the face stays free for others meanwhile.
        whole, fmt, seconds = await synthesise(
            tts_url, body, pause_ms=pause_ms, tidy=tidy, context=context, on_wait=on_wait, on_progress=on_progress
        )
        if on_audio:
            on_audio(seconds)
        block = fmt.sample_rate // 10 * _frame_bytes(fmt)  # ~100 ms
        lead, tail = _silence(fmt, SAY_LEAD_MS), _silence(fmt, SAY_TAIL_MS)

        async def buffered() -> AsyncIterator[bytes]:
            yield lead
            for start in range(0, len(whole), block):
                yield whole[start : start + block]
            yield tail

        return await send(base, face_id, fmt, buffered(), seed=seed, disclose=disclose, on_ready=on_ready)

    parts = _parts(body, pause_ms, tidy)
    if on_wait:
        on_wait()
    carry = _Carry(tts_url, body, context)
    reply = await _open_part(tts_url, body, parts, 0, None, on_progress, carry)
    fmt = reply.fmt
    block = fmt.sample_rate // 10 * _frame_bytes(fmt)  # ~100 ms

    async def streamed() -> AsyncIterator[bytes]:
        nonlocal reply
        # TTS models start speaking on their first sample. A little silence either side gives the output
        # device time to wake before the first sound, and the mouth time to close before the stream ends.
        yield _silence(fmt, SAY_LEAD_MS)
        for i, (text, pauses) in enumerate(parts):
            if i:
                reply = await _open_part(tts_url, body, parts, i, fmt, on_progress, carry)
            edges = Edges(fmt) if tidy else None
            room = carry.room(fmt)  # past this the sentence is too long to send as context: stop collecting it
            heard = bytearray()
            try:
                while data := await _cancellable(asyncio.to_thread(reply.read, block), cut=reply.cut):
                    if room and len(heard) <= room:
                        heard += data
                    if edges is None:
                        yield data
                    elif out := edges.feed(data):
                        yield out
            except OSError as exc:
                raise ClientError(f"the TTS stream broke: {exc}") from exc
            finally:
                reply.close()
            if edges is not None and (out := edges.end()):
                yield out
            if i + 1 < len(parts):
                carry.keep(text, bytes(heard), fmt)
            if pauses:
                yield _silence(fmt, pause_ms * pauses)
        yield _silence(fmt, SAY_TAIL_MS)

    try:
        return await send(base, face_id, fmt, streamed(), seed=seed, disclose=disclose, on_ready=on_ready)
    finally:
        # The generator closes each reply it reads, but one the server never asked for (it refused the
        # source, or could not be reached) is open still: the service would go on generating into it.
        reply.close()


def _silence(fmt: AudioFormat, ms: int) -> bytes:
    return bytes(fmt.sample_rate * ms // 1000 * _frame_bytes(fmt))


def _parts(body: dict, pause_ms: int, tidy: bool) -> list[tuple[str, int]]:
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ClientError("nothing to say")
    if tidy:
        text = speakable(text)
    parts = sentences(text) if pause_ms > 0 else [(text, 0)]
    return join_short(parts) if tidy else parts


MAX_BUFFERED_S = 600.0  # speech fetched whole before playing (not --stream): 10 minutes, then a clear refusal
CONTEXT_MAX_S = 15.0  # the longest previous sentence sent as context; Miso takes up to 20 s


class _Carry:
    """The previous sentence, sent with the next as context, so the voice keeps its tone across sentences.

    Miso's ``/synthesise`` contract (voluptas#4) takes ``context: [{text, audio}]``, the audio being
    base64 ``pcm_f32le`` at the service's rate: a CSM-style model then carries on from how the last
    sentence sounded instead of starting afresh from the clone's reference. The audio sent is levelled
    (`speech.tidy_audio`) first: sent as it came, each sentence copied the last one's level a little
    lower, and a briefing sank by 15 dB from its first sentence to its last. Sent only to
    an HTTP service, only for mono f32 audio, only if the body does not already have a ``context``.
    A service that refuses the field (400 or 422) is asked again without it, and not sent it again;
    one that ignores it sounds as before. Stateless: nothing is kept between utterances.
    """

    def __init__(self, tts_url: str, body: dict, enabled: bool) -> None:
        self.on = enabled and tts_url.startswith(("http://", "https://")) and "context" not in body
        self.previous: tuple[str, bytes] | None = None

    def room(self, fmt: AudioFormat) -> int:
        """The most bytes of *fmt* audio sent as context: 0 when none is (off, or not mono f32)."""
        if not self.on or fmt.format != "f32le" or fmt.channels != 1:
            return 0
        return int(CONTEXT_MAX_S * fmt.sample_rate) * _frame_bytes(fmt)

    def body(self, body: dict, text: str) -> dict:
        out = {**body, "text": text}
        if self.on and self.previous is not None:
            said, audio = self.previous
            out["context"] = [{"text": said, "audio": base64.b64encode(audio).decode("ascii")}]
        return out

    def keep(self, text: str, audio: bytes, fmt: AudioFormat, *, levelled: bool = False) -> None:
        """*text*'s audio as the next sentence's context, if it can go as one; *levelled* if `tidy_audio` already ran."""
        if 0 < len(audio) <= self.room(fmt):
            self.previous = (text, audio if levelled else tidy_audio(audio, fmt))
        else:
            self.previous = None


async def _open_tts_cancellable(tts_url: str, body: dict) -> TtsReply | WyomingReply:
    """`open_tts` in a thread. Cancelled meanwhile, the reply the thread still opens is closed, not leaked."""
    lock = threading.Lock()
    held: dict = {"abandoned": False, "reply": None}

    def run() -> TtsReply | WyomingReply:
        reply = open_tts(tts_url, body)
        with lock:
            held["reply"] = reply
            abandoned = held["abandoned"]
        if abandoned:
            reply.close()
        return reply

    def abandon() -> None:
        with lock:
            held["abandoned"] = True
            reply = held["reply"]
        if reply is not None:
            reply.close()

    return await _cancellable(asyncio.to_thread(run), cut=abandon)


async def _open_part(
    tts_url: str,
    body: dict,
    parts: list[tuple[str, int]],
    i: int,
    fmt: AudioFormat | None,
    on_progress: Callable[[int, int], None] | None,
    carry: _Carry,
) -> TtsReply | WyomingReply:
    if on_progress and len(parts) > 1:
        on_progress(i + 1, len(parts))
    request = carry.body(body, parts[i][0])
    try:
        reply = await _open_tts_cancellable(tts_url, request)
    except ServiceRefused as exc:
        if "context" not in request or exc.status not in (400, 422):
            raise
        carry.on = False  # this service does not take context: ask again without it, and stop sending it
        reply = await _open_tts_cancellable(tts_url, carry.body(body, parts[i][0]))
    if fmt is not None and reply.fmt != fmt:
        reply.close()
        raise ClientError(f"the TTS service changed its audio format mid-utterance: {reply.fmt} after {fmt}")
    return reply


async def synthesise(
    tts_url: str,
    body: dict,
    *,
    pause_ms: int = SAY_PAUSE_MS,
    tidy: bool = True,
    context: bool = False,
    on_wait: Callable[[], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[bytes, AudioFormat, float]:
    """*body*'s speech, whole, as `say` would play it: (PCM in the service's format, that format, seconds of speech).

    Sentence by sentence with pauses between, tidied unless *tidy* is off, each sentence sent with the one
    before it as context unless *context* is off (see `say`). No face is involved:
    `say` plays this into one, the editor's Voices page plays it in the browser.
    """
    parts = _parts(body, pause_ms, tidy)
    if on_wait:
        on_wait()
    pieces: list[bytes] = []
    spoken = 0
    fmt: AudioFormat | None = None
    limit = 0  # bytes of speech allowed in all, once the format is known
    carry = _Carry(tts_url, body, context)
    for i, (text, pauses) in enumerate(parts):
        reply = await _open_part(tts_url, body, parts, i, fmt, on_progress, carry)
        fmt = reply.fmt
        limit = limit or int(MAX_BUFFERED_S * fmt.sample_rate) * _frame_bytes(fmt)
        try:
            whole = await _cancellable(asyncio.to_thread(_read_capped, reply, limit - spoken), cut=reply.cut)
        except OSError as exc:
            raise ClientError(f"the TTS stream broke: {exc}") from exc
        finally:
            reply.close()
        if not whole:
            raise ClientError("the TTS service sent no audio" + (f" for sentence {i + 1}" if len(parts) > 1 else ""))
        spoken += len(whole)
        said = tidy_audio(whole, fmt) if tidy else whole
        if i + 1 < len(parts):
            carry.keep(text, said, fmt, levelled=tidy)
        pieces.append(said)
        if pauses:
            pieces.append(_silence(fmt, pause_ms * pauses))
    assert fmt is not None  # parts is never empty
    return b"".join(pieces), fmt, spoken / _frame_bytes(fmt) / fmt.sample_rate


def _read_capped(reply: TtsReply | WyomingReply, allowed: int) -> bytes:
    """All of *reply*, refusing once it passes *allowed* bytes: a service that never stops must not fill memory."""
    chunks: list[bytes] = []
    got = 0
    while data := reply.read(1 << 20):
        got += len(data)
        if got > allowed:
            raise ClientError(
                f"the TTS service sent more than {MAX_BUFFERED_S / 60:g} minutes of speech: send less text at a time, "
                "or stream it (say --stream)"
            )
        chunks.append(data)
    return b"".join(chunks)


async def _cancellable(awaitable, *, cut: Callable[[], None] | None):  # noqa: ANN001, ANN202
    """Await a thread's result; if cancelled meanwhile, *cut* what the thread is blocked on, then let the cancel through."""
    task = asyncio.ensure_future(awaitable)
    try:
        return await task
    except asyncio.CancelledError:
        if cut is not None:
            cut()
        task.cancel()
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(task, 2)
        raise
