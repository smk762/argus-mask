"""a2f/check.py, the live check of an Audio2Face server, against small fake servers. Loaded by path."""

from __future__ import annotations

import importlib.util
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from http.client import HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from websockets.asyncio.server import Server, serve

from tests.helpers import free_port

_SPEC = importlib.util.spec_from_file_location("a2f_check", Path(__file__).parent.parent / "a2f" / "check.py")
assert _SPEC is not None and _SPEC.loader is not None
check = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check)

PCM = b"\0" * (check.RATE * 4 // 2)  # half a second of silence, f32le


@contextmanager
def http(status: int, body: bytes) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_get_reports_a_server_that_is_down_as_status_0() -> None:
    status, body = check.get(f"http://127.0.0.1:{free_port()}/health")
    assert status == 0
    assert body["error"]


def test_get_reports_a_body_that_is_not_json_as_empty() -> None:
    with http(200, b"<html>not json</html>") as base:
        assert check.get(base + "/health") == (200, {})


def test_get_reads_a_json_body() -> None:
    with http(200, b'{"ready": true}') as base:
        assert check.get(base + "/health") == (200, {"ready": True})


def test_get_refuses_a_reply_over_the_size_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "MAX_REPLY_BYTES", 32)
    with http(200, b'{"ready": true, "pad": "' + b"x" * 64 + b'"}') as base:
        status, body = check.get(base + "/health")
    assert status == 0
    assert "more than" in body["error"]


@contextmanager
def raw(reply: bytes) -> Iterator[str]:
    """A TCP server that answers every connection with *reply*, then closes it."""
    listener = socket.create_server(("127.0.0.1", 0))

    def serve_forever() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                conn.recv(65536)
                conn.sendall(reply)

    threading.Thread(target=serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        listener.close()


@pytest.mark.parametrize(
    "reply",
    [
        b"SSH-2.0-OpenSSH_9.6\r\n",  # not HTTP on that port: BadStatusLine
        b'HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{"ready"',  # cut short: IncompleteRead
    ],
)
def test_get_reports_a_reply_that_is_not_http_as_status_0(reply: bytes) -> None:
    with raw(reply) as base:
        status, body = check.get(base + "/health")
    assert status == 0
    assert "did not answer as HTTP" in body["error"]


async def _drive(handler) -> tuple[Server, str]:  # noqa: ANN001
    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"ws://127.0.0.1:{port}/drive"


async def test_the_check_sends_the_server_s_token(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str | None] = []

    async def handler(ws) -> None:  # noqa: ANN001
        sent.append(ws.request.headers.get("Authorization"))
        await ws.recv()
        await ws.send(json.dumps({"error": "busy"}))

    server, url = await _drive(handler)
    async with server:
        monkeypatch.setenv("A2F_TOKEN", "s3cret")
        assert await check.stream(url, PCM) == {"error": "busy"}
        monkeypatch.delenv("A2F_TOKEN")
        await check.stream(url, PCM)
    assert sent == ["Bearer s3cret", None]


async def test_a_stream_closed_without_its_end_marker_fails() -> None:
    async def handler(ws) -> None:  # noqa: ANN001
        await ws.recv()
        await ws.send(json.dumps({"blendshapes": ["jawOpen"]}))
        async for message in ws:
            if isinstance(message, str) and json.loads(message).get("end"):
                await ws.send(json.dumps({"i": 0, "weights": [0.5]}))
                return  # closes cleanly, no {"end": true}

    server, url = await _drive(handler)
    async with server:
        with pytest.raises(RuntimeError, match="end marker"):
            await check.stream(url, PCM)


async def test_a_mid_stream_error_is_the_one_raised_when_the_server_closes() -> None:
    async def handler(ws) -> None:  # noqa: ANN001
        await ws.recv()
        await ws.send(json.dumps({"blendshapes": ["jawOpen"]}))
        await ws.recv()  # the first chunk of audio
        await ws.send(json.dumps({"error": "the model fell over"}))
        # and the socket closes, while the client is still sending

    server, url = await _drive(handler)
    async with server:
        with pytest.raises(RuntimeError, match="the model fell over"):
            await check.stream(url, PCM, realtime=True)


async def test_a_whole_stream_returns_its_frames() -> None:
    async def handler(ws) -> None:  # noqa: ANN001
        await ws.recv()
        await ws.send(json.dumps({"blendshapes": ["jawOpen"]}))
        async for message in ws:
            if isinstance(message, str) and json.loads(message).get("end"):
                await ws.send(json.dumps({"i": 0, "weights": [0.5]}))
                await ws.send(json.dumps({"end": True}))
                return

    server, url = await _drive(handler)
    async with server:
        result = await check.stream(url, PCM)
    assert result["names"] == ["jawOpen"]
    assert result["frames"] == [[0.5]]


def test_a_malformed_address_is_a_status_zero_not_an_exception() -> None:
    url = "http://[::1"
    status, body = check.get(url)
    assert status == 0 and "give the server's address" in body["error"]


@contextmanager
def raw_handler(handle: Callable[[socket.socket, threading.Event], None]) -> Iterator[str]:
    """A TCP server that passes each accepted connection and a stop event to *handle*."""
    listener = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def serve_forever() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=_run_conn, args=(conn, stop, handle), daemon=True).start()

    threading.Thread(target=serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        stop.set()
        listener.close()


def _run_conn(
    conn: socket.socket,
    stop: threading.Event,
    handle: Callable[[socket.socket, threading.Event], None],
) -> None:
    with conn, suppress(OSError):
        conn.recv(65536)
        handle(conn, stop)


def test_get_times_out_when_peer_stalls_after_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "DEADLINE_S", 0.25)

    def stall(conn: socket.socket, stop: threading.Event) -> None:
        stop.wait(0.1)  # slow headers consume part of the deadline
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n")
        stop.wait(5)

    with raw_handler(stall) as base:
        status, body = check.get(base + "/health")
    assert status == 0
    assert "did not finish answering" in body["error"]


def test_get_bounds_a_trickling_reply_to_the_whole_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "DEADLINE_S", 0.2)
    payload = b'{"ready": true' + b" " * 25 + b"}"

    def trickle(conn: socket.socket, stop: threading.Event) -> None:
        conn.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {len(payload)}\r\n\r\n".encode())
        for byte in payload:
            if stop.wait(0.04):
                return
            conn.sendall(bytes([byte]))

    with raw_handler(trickle) as base:
        start = time.monotonic()
        status, body = check.get(base + "/health")
        elapsed = time.monotonic() - start
    assert status == 0
    assert "did not finish answering" in body["error"]
    assert elapsed < 0.8


def test_read_reply_applies_remaining_deadline_to_an_untimed_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "DEADLINE_S", 0.2)
    server_sock, client_sock = socket.socketpair()
    done = threading.Event()
    server_sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n")

    def close_later() -> None:
        done.wait(0.8)
        server_sock.close()

    thread = threading.Thread(target=close_later, daemon=True)
    thread.start()
    try:
        client_sock.settimeout(None)
        reply = HTTPResponse(client_sock)
        reply.begin()
        start = time.monotonic()
        result = check._read_reply(reply, start + 0.2, "http://127.0.0.1/health")
        elapsed = time.monotonic() - start
        reply.close()
    finally:
        done.set()
        client_sock.close()
        thread.join(5)
    assert isinstance(result, dict) and "did not finish answering" in result["error"]
    assert elapsed < 0.6


def test_read_reply_fails_immediately_when_no_time_remains(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check.time, "monotonic", lambda: 100.0)

    class UnreadReply:
        def read(self, _: int) -> bytes:
            raise AssertionError("read must not be called when the deadline has passed")

    result = check._read_reply(UnreadReply(), 100.0, "http://127.0.0.1/health")
    assert isinstance(result, dict) and "did not finish answering" in result["error"]


def test_connect_refuses_token_over_plain_ws_to_remote_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """A2F_TOKEN is never sent over plain ws:// to a remote host unless opted into via ARGUS_PLAIN_HTTP_KEY_HOSTS."""
    monkeypatch.setenv("A2F_TOKEN", "secret-token")
    monkeypatch.delenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", raising=False)
    calls: list[tuple[str, dict | None]] = []

    def fake_connect(url: str, *, additional_headers=None, **_kwargs):  # noqa: ANN001, ANN202
        calls.append((url, additional_headers))
        return object()

    monkeypatch.setattr(check.websockets, "connect", fake_connect)

    with pytest.raises(ValueError, match="A2F_TOKEN is not sent"):
        check.connect("ws://remote.example:8112/drive")
    assert calls == []

    check.connect("ws://127.0.0.1:8112/drive")
    check.connect("wss://remote.example:8112/drive")
    monkeypatch.setenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", "remote.example")
    check.connect("ws://remote.example:8112/drive")
    assert [url for url, _ in calls] == [
        "ws://127.0.0.1:8112/drive",
        "wss://remote.example:8112/drive",
        "ws://remote.example:8112/drive",
    ]
    assert all(h == {"Authorization": "Bearer secret-token"} for _, h in calls)
