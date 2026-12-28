"""The TTS and session clients against malformed URLs and misbehaving servers: a ClientError, and no socket left open."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import socket
import threading
import time
import urllib.error
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from argus_mask import client
from argus_mask.client import ClientError
from argus_mask.models import AudioFormat


@contextmanager
def one_shot_server(serve: Callable[[socket.socket], None]) -> Iterator[tuple[int, threading.Event]]:
    """A listener that hands its first connection to *serve*; the event is set once *serve* returns, or fails. A
    failure of *serve*'s own (an assert in it) fails the test at the end of the with, not only in the thread's log."""
    listener = socket.create_server(("127.0.0.1", 0))
    done = threading.Event()
    failed: list[BaseException] = []

    def run() -> None:
        try:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                with contextlib.suppress(OSError):
                    serve(conn)
        except BaseException as exc:  # noqa: BLE001 - handed to the test, below
            failed.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1], done
    finally:
        # close() alone does not wake an accept() blocked in another thread on Linux; shutdown() does.
        with contextlib.suppress(OSError):
            listener.shutdown(socket.SHUT_RDWR)
        listener.close()
        thread.join(5)
    # After the finally, not in it: a failure in the with-body is reported as itself, never as this.
    assert not thread.is_alive(), "the one-shot server's thread outlived it"
    if failed:
        raise failed[0]


def test_a_server_no_client_reaches_stops_at_once() -> None:
    """Leaving the server unused releases its accept() at once, not after the 5 s join."""
    started = time.monotonic()
    with one_shot_server(lambda _conn: None) as (_, done):
        pass
    assert time.monotonic() - started < 2
    assert done.is_set()


def test_a_failure_in_the_servers_own_code_fails_the_test_and_releases_its_waiters() -> None:
    """An assert in *serve* is not lost in the thread: whoever waits on the event is released, and the with raises."""

    def serve(_conn: socket.socket) -> None:
        raise AssertionError("the client sent the wrong thing")

    with pytest.raises(AssertionError, match="wrong thing"), one_shot_server(serve) as (port, done):
        socket.create_connection(("127.0.0.1", port), timeout=5).close()
        assert done.wait(5)


def wyoming_event(kind: str, data: dict | None = None) -> bytes:
    return json.dumps({"type": kind, **({"data": data} if data is not None else {})}).encode() + b"\n"


@pytest.mark.parametrize("base", ["HTTPS://host:8109", "Wss://host:8109", "wss://host:8109"])
def test_a_tls_base_in_any_case_opens_a_tls_socket(base: str) -> None:
    assert client.source_url(base, "f") == "wss://host:8109/session/f/source"


def test_an_unknown_scheme_is_refused_not_sent_plaintext() -> None:
    assert client.view_url("HTTP://host", "f") == "ws://host/session/f/view"
    with pytest.raises(ClientError):
        client.source_url("ftp://host", "f")


@pytest.mark.parametrize("url", ["http://host/", "http://host/foo/", "http://host/foo"])
def test_a_url_without_synthesise_has_no_http_base(url: str) -> None:
    assert client.http_base(url) is None


def test_a_synthesise_url_keeps_its_base() -> None:
    assert client.http_base("http://host/synthesise/") == "http://host"
    assert client.http_base("http://host/api/synthesize/stream") == "http://host/api"
    assert client.http_base("http://host/api/voice/synthesise/pcm") == "http://host/api/voice"  # rag-chat


def _received(raw: bytes) -> object:
    a, b = socket.socketpair()
    with a, b:
        a.sendall(raw)
        a.shutdown(socket.SHUT_WR)
        return client.WyomingReply.receive(b, b"")


@pytest.mark.parametrize(
    "raw",
    [
        b'{"type": "info", "data_length": 5}\n{oops',  # data that is not JSON
        b'{"type": "info", "data_length": 2}\n\xff\xfe',  # nor UTF-8
        b'{"type": "audio-chunk", "data_length": -3}\n{}xyz',  # a negative length
        b'{"type": "audio-chunk", "payload_length": 1000000000000}\n',  # a length past any sane event
    ],
)
def test_a_malformed_wyoming_event_is_a_client_error(raw: bytes) -> None:
    with pytest.raises(ClientError):
        _received(raw)


def _reply(raw: bytes) -> client.WyomingReply:
    a, b = socket.socketpair()
    with a:
        a.sendall(raw)
    return client.WyomingReply(b, AudioFormat(sample_rate=16000), b"")


def test_a_wyoming_server_that_closes_before_audio_stop_cut_the_speech_short() -> None:
    chunk = json.dumps({"type": "audio-chunk", "payload_length": 4}).encode() + b"\n\x01\x00\x02\x00"
    reply = _reply(chunk)
    with pytest.raises(ClientError, match="before audio-stop"):
        reply.read()
    reply.close()
    whole = _reply(chunk + wyoming_event("audio-stop", {"timestamp": 0}))
    assert whole.read() == b"\x01\x00\x02\x00"  # an audio-stop ends it as before
    whole.close()


@pytest.mark.parametrize(
    "start", [{"rate": "22k", "width": 2, "channels": 1}, {"rate": 22050, "width": [2], "channels": 1}]
)
def test_a_malformed_audio_start_is_refused_and_the_socket_closed(start: dict) -> None:
    closed = threading.Event()

    def serve(conn: socket.socket) -> None:
        conn.recv(65536)
        conn.sendall(wyoming_event("audio-start", start))
        if conn.recv(1) == b"":
            closed.set()

    with one_shot_server(serve) as (port, done):
        with pytest.raises(ClientError):
            client.open_wyoming(f"wyoming://127.0.0.1:{port}", {"text": "hello"})
        assert done.wait(5) and closed.is_set(), "the client left the socket open"


@pytest.mark.parametrize("url", ["wyoming://host:abc", "wyoming://host:99999"])
def test_a_bad_wyoming_port_is_a_client_error(url: str) -> None:
    with pytest.raises(ClientError):
        client.open_wyoming(url, {"text": "hello"})
    with pytest.raises(ClientError):
        client.tts_voices(url)


@pytest.mark.parametrize("url", ["http://host:abc/synthesise", "http://host:99999/synthesise"])
def test_a_bad_http_port_is_a_client_error(url: str) -> None:
    with pytest.raises(ClientError):
        client.open_tts(url, {"text": "hello"})


def test_describe_gives_up_on_a_server_that_never_describes_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "VOICES_TIMEOUT_S", 0.5)

    def serve(conn: socket.socket) -> None:
        conn.recv(65536)
        for _ in range(100):  # chatter, each event well inside the per-read timeout
            conn.sendall(wyoming_event("ping"))
            time.sleep(0.05)

    with one_shot_server(serve) as (port, _):
        started = time.monotonic()
        with pytest.raises(ClientError):
            client.tts_voices(f"wyoming://127.0.0.1:{port}")
        assert time.monotonic() - started < 2


def test_an_info_that_is_not_an_object_lists_no_voices() -> None:
    def serve(conn: socket.socket) -> None:
        conn.recv(65536)
        conn.sendall(b'{"type": "info", "data": [1, 2]}\n')

    with one_shot_server(serve) as (port, _):
        assert client.tts_voices(f"wyoming://127.0.0.1:{port}") == []


def test_an_error_status_whose_body_breaks_is_still_a_refusal() -> None:
    def serve(conn: socket.socket) -> None:
        conn.recv(65536)
        conn.sendall(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 100\r\n\r\nshort")

    with one_shot_server(serve) as (port, _), pytest.raises(client.ServiceRefused) as refused:
        client.open_tts(f"http://127.0.0.1:{port}/synthesise", {"text": "hello"})
    assert refused.value.status == 500


def test_an_error_reply_is_read_no_further_than_its_detail_needs() -> None:
    """A refusal that promises a body far larger than any detail: only the detail's bytes are read, so the client
    neither buffers it nor waits on the rest (here held back until the call is over)."""
    release = threading.Event()

    def serve(conn: socket.socket) -> None:
        conn.recv(65536)
        conn.sendall(
            b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 1000000000\r\n\r\n" + b"x" * 500 + b"y" * 100
        )
        release.wait(5)

    with one_shot_server(serve) as (port, _):
        try:
            with pytest.raises(client.ServiceRefused) as refused:
                client._http_call("DELETE", f"http://127.0.0.1:{port}/clones/v", None, {}, 2)
        finally:
            release.set()
    assert refused.value.status == 500
    assert str(refused.value) == f"the TTS service answered 500: {'x' * 500}"


def test_a_reply_in_a_format_it_does_not_take_is_refused_and_the_socket_closed() -> None:
    closed = threading.Event()

    def serve(conn: socket.socket) -> None:
        request = b""
        while not request.endswith(b"}"):  # the headers and the JSON body, which may come apart
            chunk = conn.recv(65536)
            if not chunk:
                return
            request += chunk
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nX-Sample-Rate: 24000\r\nX-Audio-Format: mp3\r\n"
            b"Content-Length: 100\r\n\r\nab"
        )
        try:
            if conn.recv(1) == b"":
                closed.set()
        except ConnectionResetError:  # closed with the body unread
            closed.set()

    with one_shot_server(serve) as (port, done):
        with pytest.raises(ClientError) as refused:  # the traceback, held here, must not hold the socket open
            client.open_tts(f"http://127.0.0.1:{port}/synthesise", {"text": "hello"})
        assert done.wait(5) and closed.is_set(), "the client left the socket open"
    assert "X-Audio-Format='mp3'" in str(refused.value)


def test_a_deadline_does_not_outlive_its_read() -> None:
    a, b = socket.socketpair()
    with a, b:
        b.settimeout(None)
        a.sendall(wyoming_event("info", {}))
        event, _ = client.WyomingReply.receive(b, b"", time.monotonic() + 5)
        assert event is not None and event[0] == "info"
        assert b.gettimeout() is None, "a later read without a deadline would time out"


def test_a_reply_opened_after_its_utterance_was_cancelled_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    release, closed = threading.Event(), threading.Event()

    class Reply:
        fmt = None

        def close(self) -> None:
            closed.set()

    def slow_open(tts_url: str, body: dict) -> Reply:
        release.wait(5)  # still connecting when the utterance is cancelled
        return Reply()

    monkeypatch.setattr(client, "open_tts", slow_open)

    async def main() -> None:
        carry = client._Carry("http://tts/synthesise", {"text": "Hello."}, False)
        task = asyncio.create_task(
            client._open_part("http://tts/synthesise", {"text": "Hello."}, [("Hello.", 0)], 0, None, None, carry)
        )
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()  # the open completes after the cancel

    asyncio.run(main())
    assert closed.wait(5), "the reply opened after the cancel was never closed"


def test_a_garbled_http_voices_reply_is_no_answer_not_a_crash() -> None:
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(5)

    def serve() -> None:
        for _ in range(2):  # /speakers, then /clones
            with contextlib.suppress(OSError):
                conn, _ = listener.accept()
                with conn:
                    conn.recv(65536)
                    conn.sendall(b"not http at all\r\n\r\n")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        assert client._http_voices(f"http://127.0.0.1:{listener.getsockname()[1]}/synthesise") is None
    finally:
        listener.close()
        thread.join(5)


@contextmanager
def _tts_that_loads(busy_answers: int) -> Iterator[tuple[str, list[str]]]:
    """An HTTP TTS whose ``/speakers`` answers 503 *busy_answers* times before it lists one speaker."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            loading = self.path == "/speakers" and asked.count("/speakers") <= busy_answers
            body = {"error": "Model still loading"} if loading else {"speakers": [{"id": "Ana", "name": "Ana"}]}
            if self.path == "/clones":
                body = {"clones": []}
            raw = json.dumps(body).encode()
            self.send_response(503 if loading else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/synthesise", asked
    finally:
        server.shutdown()
        server.server_close()


def test_a_tts_still_loading_its_model_is_asked_again_not_listed_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "VOICES_LOADING_POLL_S", 0.01)
    with _tts_that_loads(busy_answers=2) as (url, asked):
        voices = client._http_voices(url)
    assert [v["name"] for v in voices or []] == ["speaker:Ana"]
    assert asked.count("/speakers") == 3


def test_a_tts_that_never_finishes_loading_says_so_instead_of_listing_no_voices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client, "VOICES_LOADING_POLL_S", 0.01)
    monkeypatch.setattr(client, "VOICES_LOADING_WAIT_S", 0.05)
    with _tts_that_loads(busy_answers=10**6) as (url, _), pytest.raises(ClientError, match="still loading"):
        client._http_voices(url)


@pytest.mark.parametrize(
    "url", ["file:///etc/synthesise", "ftp://host/synthesise", "wyoming://[::1"], ids=["file", "ftp", "unparsable"]
)
def test_only_an_http_tts_address_has_an_http_base(url: str) -> None:
    """urllib also opens file: and ftp:; http_base, which every HTTP voices call goes through, answers None for them
    (and for a URL that will not parse) instead of handing them on."""
    assert client.http_base(url) is None


def test_an_http_base_reads_the_scheme_as_urls_do() -> None:
    """A scheme is case-insensitive: an upper-case HTTP address is still the /synthesise contract."""
    assert client.http_base("HTTP://host:8034/synthesise") == "http://host:8034"


def test_an_http_call_refuses_a_url_that_is_not_http(tmp_path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("{}")
    with pytest.raises(ClientError, match="not an http"):
        client._http_call("GET", secret.as_uri(), None, {}, 1)


@contextmanager
def http_server(handle: Callable[[object], None]) -> Iterator[tuple[str, list]]:
    """An HTTP server on loopback whose GET/POST/DELETE all go to *handle*; also the requests it saw (path, headers)."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: list = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            pass

        def answer(self) -> None:
            seen.append((self.path, dict(self.headers)))
            handle(self)

        do_GET = do_POST = do_DELETE = answer  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _redirect_to(where: Callable[[object], str]) -> Callable[[object], None]:
    def handle(req) -> None:  # noqa: ANN001
        if req.path.startswith("/moved"):
            body = b'{"ok": true}'
            req.send_response(200)
            req.send_header("Content-Length", str(len(body)))
            req.end_headers()
            req.wfile.write(body)
            return
        req.send_response(302)
        req.send_header("Location", where(req))
        req.send_header("Content-Length", "0")
        req.end_headers()

    return handle


def test_an_http_call_never_follows_a_redirect_to_another_host_with_its_headers() -> None:
    """127.0.0.1 redirects to localhost, the same server under another host name: refused before it is asked, so
    the Authorization header goes nowhere but the host it was meant for."""
    port: list[int] = []
    with http_server(_redirect_to(lambda req: f"http://localhost:{port[0]}/moved")) as (url, seen):
        port.append(int(url.rsplit(":", 1)[1]))
        with pytest.raises(ClientError, match="redirected to .* another host"):
            client._http_call("GET", f"{url}/clones/v", None, {"Authorization": "Bearer secret"}, 5)
    assert [path for path, _ in seen] == ["/clones/v"]


def test_an_http_call_follows_a_redirect_on_the_same_host() -> None:
    with http_server(_redirect_to(lambda req: "/moved")) as (url, seen):
        assert client._http_call("GET", f"{url}/clones/v", None, {}, 5) == {"ok": True}
    assert [path for path, _ in seen] == ["/clones/v", "/moved"]


def test_an_http_call_refuses_a_reply_larger_than_any_it_expects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "MAX_REPLY_BYTES", 1000)

    def flood(req) -> None:  # noqa: ANN001
        body = b'{"pad": "' + b"x" * 5000 + b'"}'
        req.send_response(200)
        req.send_header("Content-Length", str(len(body)))
        req.end_headers()
        req.wfile.write(body)

    with http_server(flood) as (url, _), pytest.raises(ClientError, match="more than"):
        client._http_call("DELETE", f"{url}/clones/v", None, {}, 5)


# --- the clone token: argus-echo closes /clone-voice and DELETE /clones/<id> to a named consumer's token ----------

CLONE_TOKEN = "m" * 32


def _json_ok(req) -> None:  # noqa: ANN001
    body = b'{"ok": true}'
    req.send_response(200)
    req.send_header("Content-Length", str(len(body)))
    req.end_headers()
    req.wfile.write(body)


def _clone_and_delete(url: str) -> None:
    tts = f"{url}/synthesise/stream"
    client.clone_voice(tts, "v", "Voice", [("a.wav", b"RIFF")], "hello")
    client.delete_voice(tts, "v")


def test_the_clone_routes_carry_the_clone_token_and_nothing_else_does(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(client.CLONE_TOKEN_VAR, f" {CLONE_TOKEN} ")
    with http_server(_json_ok) as (url, seen):
        _clone_and_delete(url)
        client.tts_health(f"{url}/synthesise/stream")
        client.tts_voices(f"{url}/synthesise/stream")
    clone_paths = {"/clone-voice", "/clones/v"}
    clone_reqs = [(path, headers.get("Authorization")) for path, headers in seen if path in clone_paths]
    other_reqs = [(path, headers.get("Authorization")) for path, headers in seen if path not in clone_paths]
    assert {path for path, _ in clone_reqs} == clone_paths
    assert all(auth == f"Bearer {CLONE_TOKEN}" for _, auth in clone_reqs), clone_reqs
    assert other_reqs
    assert all(auth is None for _, auth in other_reqs), other_reqs


def test_no_clone_token_means_no_authorization_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(client.CLONE_TOKEN_VAR, raising=False)
    with http_server(_json_ok) as (url, seen):
        _clone_and_delete(url)
    assert [path for path, _ in seen] == ["/clone-voice", "/clones/v"]
    assert all("Authorization" not in headers for _, headers in seen)


@pytest.mark.parametrize(
    ("url", "allowed", "refused"),
    [
        ("https://tts.example", "", None),
        ("http://localhost:8031", "", None),
        ("http://127.0.0.1:8031", "", None),
        ("http://[::1]:8031", "", None),
        ("http://morpheus:8031", "", "morpheus:8031"),
        ("http://morpheus", "", "morpheus:80"),
        ("http://localhost.evil.example:8031", "", "localhost.evil.example:8031"),
        ("http://morpheus:8031", "other, Morpheus:8031", None),
        ("http://morpheus:8031", "morpheus", None),
        ("http://morpheus:8031", "morpheus:9000", "morpheus:8031"),
        ("http://morpheus:8031", "morph", "morpheus:8031"),
    ],
)
def test_which_hosts_would_get_the_token_in_cleartext(
    monkeypatch: pytest.MonkeyPatch, url: str, allowed: str, refused: str | None
) -> None:
    monkeypatch.setenv(client.PLAIN_HTTP_KEY_HOSTS_VAR, allowed)
    from argus_cortex.net import plaintext_credential_host  # noqa: PLC0415

    assert plaintext_credential_host(url) == refused  # the rule _clone_auth applies


def test_the_clone_token_never_goes_to_a_plain_http_host_nobody_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refused before anything is opened: the message names the host and both ways out, never the token."""
    monkeypatch.setenv(client.CLONE_TOKEN_VAR, CLONE_TOKEN)
    monkeypatch.delenv(client.PLAIN_HTTP_KEY_HOSTS_VAR, raising=False)
    opened: list[str] = []
    monkeypatch.setattr(client, "open_http", lambda url, **_: opened.append(url))
    tts = "http://morpheus:8031/synthesise/stream"
    for call in (
        lambda: client.clone_voice(tts, "v", "Voice", [("a.wav", b"RIFF")], "hello"),
        lambda: client.delete_voice(tts, "v"),
    ):
        with pytest.raises(ClientError, match="morpheus:8031 over plain http") as refused:
            call()
        assert CLONE_TOKEN not in str(refused.value)
        assert client.PLAIN_HTTP_KEY_HOSTS_VAR in str(refused.value)
    assert opened == []


def test_a_plain_http_host_gets_the_calls_without_a_token_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(client.CLONE_TOKEN_VAR, raising=False)
    assert client._clone_auth("http://morpheus:8031") == {}


def _speech(req) -> None:  # noqa: ANN001
    """argus-echo's stream for an owned clone: anyone but the owner is told there is no such clone."""
    asked = json.loads(req.rfile.read(int(req.headers["Content-Length"])))
    owner = req.headers.get("Authorization") == f"Bearer {CLONE_TOKEN}"
    refused = asked.get("voice_clone_id") == "owned" and not owner
    body = b'{"detail": "Voice clone not found"}' if refused else b"\x00" * 8
    req.send_response(422 if refused else 200)
    for name, value in (("X-Sample-Rate", "24000"), ("X-Audio-Format", "pcm_f32le"), ("X-Channels", "1")):
        req.send_header(name, value)
    req.send_header("Content-Length", str(len(body)))
    req.end_headers()
    req.wfile.write(body)


def test_speech_in_a_stored_clone_carries_the_clone_token_and_other_speech_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(client.CLONE_TOKEN_VAR, CLONE_TOKEN)
    bodies = ({"voice_clone_id": "owned"}, {"speaker": "0"}, {})
    with http_server(_speech) as (url, seen):
        for body in bodies:
            client.open_tts(f"{url}/synthesise/stream", {"text": "hello", **body}).close()
        # agent-composer's rag-chat: a bearer there is its own user's key
        client.open_tts(f"{url}/synthesise/pcm", {"text": "hello", "voice_clone_id": "open"}).close()
        client.open_tts(f"{url}/tts", {"text": "hello", "voice_clone_id": "open"}).close()  # not echo's contract
    assert [headers.get("Authorization") for _, headers in seen] == [f"Bearer {CLONE_TOKEN}", None, None, None, None]


def test_speech_goes_without_the_token_where_it_may_not_go_and_a_refusal_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from argus_cortex import net  # noqa: PLC0415

    monkeypatch.setenv(client.CLONE_TOKEN_VAR, CLONE_TOKEN)
    monkeypatch.setattr(net, "plaintext_credential_host", lambda url: "morpheus:8031")
    with http_server(_speech) as (url, seen):
        client.open_tts(f"{url}/synthesise/stream", {"text": "hello", "voice_clone_id": "open"}).close()
        with pytest.raises(
            client.ServiceRefused, match="Voice clone not found.*morpheus:8031 over plain http"
        ) as refused:
            client.open_tts(f"{url}/synthesise/stream", {"text": "hello", "voice_clone_id": "owned"})
    assert refused.value.status == 422
    assert CLONE_TOKEN not in str(refused.value)
    assert all("Authorization" not in headers for _, headers in seen)


API_TOKEN = "a" * 32


def test_speech_carries_the_api_token_to_a_configured_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """argus-echo off loopback refuses all speech without a token; a clone's own token wins where there is one."""
    monkeypatch.setenv(client.API_TOKEN_VAR, f" {API_TOKEN} ")
    monkeypatch.setenv(client.CLONE_TOKEN_VAR, CLONE_TOKEN)
    with http_server(_speech) as (url, seen):
        monkeypatch.setenv("ARGUS_MASK_TTS_URL", f"{url}/synthesise/stream")
        for body in ({"speaker": "0"}, {}, {"voice_clone_id": "owned"}):
            client.open_tts(f"{url}/synthesise/stream", {"text": "hello", **body}).close()
        monkeypatch.delenv(client.CLONE_TOKEN_VAR)
        client.open_tts(f"{url}/synthesise/stream", {"text": "hello", "voice_clone_id": "open"}).close()
        client.open_tts(f"{url}/synthesise/pcm", {"text": "hello"}).close()  # rag-chat: its own user's key goes there
    api = f"Bearer {API_TOKEN}"
    assert [headers.get("Authorization") for _, headers in seen] == [api, api, f"Bearer {CLONE_TOKEN}", api, None]


def test_the_api_token_goes_to_the_other_configured_services(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not only to the default one: each service in ARGUS_MASK_TTS_SERVICES, and no other on the same machine."""
    monkeypatch.setenv(client.API_TOKEN_VAR, API_TOKEN)
    with (
        http_server(_speech) as (default, at_default),
        http_server(_speech) as (other, at_other),
        http_server(_speech) as (unnamed, at_unnamed),
    ):
        monkeypatch.setenv("ARGUS_MASK_TTS_URL", f"{default}/synthesise/stream")
        monkeypatch.setenv("ARGUS_MASK_TTS_SERVICES", f"{other}/synthesise/stream")
        for url in (other, unnamed):
            client.open_tts(f"{url}/synthesise/stream", {"text": "hello"}).close()
    assert at_default == []
    assert [headers.get("Authorization") for _, headers in at_other] == [f"Bearer {API_TOKEN}"]
    assert [headers.get("Authorization") for _, headers in at_unnamed] == [None]


def test_every_grok_voice_carries_the_clone_token_and_never_the_api_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Grok bills per character: echo speaks there only for a named consumer, in a built-in voice too."""
    monkeypatch.setenv(client.API_TOKEN_VAR, API_TOKEN)
    monkeypatch.setenv(client.CLONE_TOKEN_VAR, CLONE_TOKEN)

    def grok(req) -> None:  # noqa: ANN001
        if req.headers.get("Authorization") == f"Bearer {CLONE_TOKEN}":
            return _speech(req)
        req.rfile.read(int(req.headers["Content-Length"]))
        req.send_response(401)
        req.send_header("Content-Length", "0")
        req.end_headers()
        return None

    with http_server(grok) as (url, seen):
        monkeypatch.setenv("ARGUS_GROK_URL", url)
        for body in ({"speaker": "ara"}, {}, {"voice_clone_id": "k3x9q2ab"}):
            client.open_tts(f"{url}/synthesise/stream", {"text": "hello", **body}).close()
        monkeypatch.delenv(client.CLONE_TOKEN_VAR)
        with pytest.raises(client.ServiceRefused, match=f"named consumer: set {client.CLONE_TOKEN_VAR}"):
            client.open_tts(f"{url}/synthesise/stream", {"text": "hello", "speaker": "ara"})
    assert [h.get("Authorization") for _, h in seen] == [f"Bearer {CLONE_TOKEN}"] * 3 + [None]


def test_the_api_token_never_goes_to_a_service_nobody_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """The editor's page may name any TTS service: that one is asked without the token, and a refusal says why."""
    monkeypatch.setenv(client.API_TOKEN_VAR, API_TOKEN)
    monkeypatch.delenv(client.CLONE_TOKEN_VAR, raising=False)
    monkeypatch.setenv("ARGUS_MASK_TTS_URL", "https://tts.example/synthesise/stream")
    with http_server(_speech) as (url, seen):
        client.open_tts(f"{url}/synthesise/stream", {"text": "hello"}).close()
        with pytest.raises(client.ServiceRefused, match="own settings") as refused:
            client.open_tts(f"{url}/synthesise/stream", {"text": "hello", "voice_clone_id": "owned"})
    assert API_TOKEN not in str(refused.value)
    assert all("Authorization" not in headers for _, headers in seen)


def test_the_api_token_never_goes_to_a_plain_http_host_nobody_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(client.API_TOKEN_VAR, API_TOKEN)
    monkeypatch.delenv(client.PLAIN_HTTP_KEY_HOSTS_VAR, raising=False)
    tts = "http://morpheus:8141/synthesise/stream"
    monkeypatch.setenv("ARGUS_MASK_TTS_URL", tts)
    auth, why = client._speech_auth(tts, {"text": "hello"})
    assert auth == {}
    assert "morpheus:8141 over plain http" in why and API_TOKEN not in why
    monkeypatch.setenv(client.PLAIN_HTTP_KEY_HOSTS_VAR, "morpheus:8141")
    assert client._speech_auth(tts, {"text": "hello"}) == ({"Authorization": f"Bearer {API_TOKEN}"}, "")


def test_a_refused_clone_token_says_whose_token_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(client.CLONE_TOKEN_VAR, CLONE_TOKEN)

    def unauthorised(req) -> None:  # noqa: ANN001
        body = b'{"detail": "Not authenticated"}'
        req.send_response(401)
        req.send_header("Content-Length", str(len(body)))
        req.end_headers()
        req.wfile.write(body)

    with http_server(unauthorised) as (url, _), pytest.raises(client.ServiceRefused, match="clone token") as refused:
        client.delete_voice(f"{url}/synthesise/stream", "v")
    assert refused.value.status == 401
    assert client.CLONE_TOKEN_VAR in str(refused.value)
    assert CLONE_TOKEN not in str(refused.value)


def test_a_redirect_from_https_to_http_is_never_followed() -> None:
    """The same host over plain http: the bearer would cross in cleartext."""
    import urllib.request

    handler = client._SameHostRedirects()
    asked = urllib.request.Request("https://tts.example/clones/v", headers={"Authorization": "Bearer secret"})
    with pytest.raises(ClientError, match="redirected to"):
        handler.redirect_request(asked, None, 302, "Found", {}, "http://tts.example/clones/v")
    assert handler.redirect_request(asked, None, 302, "Found", {}, "https://tts.example/moved") is not None


@pytest.mark.parametrize(
    ("asked_url", "newurl"),
    [
        ("https://tts.example:8443/clones/v", "https://tts.example:9000/clones/v"),
        ("https://tts.example/clones/v", "https://tts.example:8443/clones/v"),
        ("http://tts.example:8141/clones/v", "http://tts.example/clones/v"),
        ("http://tts.example:8141/clones/v", "https://tts.example/clones/v"),
    ],
)
def test_a_redirect_to_another_port_on_the_same_host_is_never_followed(asked_url: str, newurl: str) -> None:
    """Another port is another service on that machine: the bearer must not reach it."""
    import urllib.request

    handler = client._SameHostRedirects()
    asked = urllib.request.Request(asked_url, headers={"Authorization": "Bearer secret"})
    with pytest.raises(ClientError, match="another host, port or scheme"):
        handler.redirect_request(asked, None, 302, "Found", {}, newurl)


@pytest.mark.parametrize(
    ("asked_url", "newurl"),
    [
        ("https://tts.example:8443/clones/v", "https://tts.example:8443/moved"),
        ("https://tts.example/clones/v", "https://tts.example:443/moved"),
        ("http://tts.example/clones/v", "https://tts.example/clones/v"),
    ],
)
def test_a_redirect_on_the_same_port_or_up_to_https_is_followed(asked_url: str, newurl: str) -> None:
    import urllib.request

    handler = client._SameHostRedirects()
    asked = urllib.request.Request(asked_url)
    assert handler.redirect_request(asked, None, 302, "Found", {}, newurl) is not None


@pytest.mark.parametrize("voice_id", ["", "   ", ".", ".."])
def test_a_blank_voice_id_never_reaches_the_clone_collection(monkeypatch: pytest.MonkeyPatch, voice_id: str) -> None:
    """``DELETE …/clones/`` would address every stored clone, not one."""
    with http_server(_json_ok) as (url, seen), pytest.raises(ClientError, match="no voice to delete"):
        client.delete_voice(f"{url}/synthesise/stream", voice_id)
    assert seen == []


@contextlib.contextmanager
def _answers(send) -> Iterator[str]:  # noqa: ANN001 - writes one 200 reply's body to the handler it is given
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            with contextlib.suppress(OSError):
                send(self.wfile)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/synthesise"
    finally:
        server.shutdown()
        server.server_close()


def test_a_health_reply_over_the_cap_is_not_read_into_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "MAX_REPLY_BYTES", 1000)
    with _answers(lambda out: out.write(b'{"engine": "' + b"x" * 5000 + b'"}')) as url:
        assert client.tts_health(url) is None
    with _answers(lambda out: out.write(b'{"engine": "miso"}')) as url:
        assert client.tts_health(url) == {"engine": "miso"}


def test_a_health_reply_that_trickles_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each read is inside the socket's timeout: only the whole reply's deadline ends this one."""
    monkeypatch.setattr(client, "VOICES_TIMEOUT_S", 0.2)

    def trickle(out) -> None:  # noqa: ANN001
        out.write(b'{"engine": "miso"')
        for _ in range(20):
            out.write(b" ")
            out.flush()
            time.sleep(0.05)
        out.write(b"}")

    with _answers(trickle) as url:
        assert client.tts_health(url) is None


def test_clones_still_loading_have_their_own_wait_after_speakers_used_theirs(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    monkeypatch.setattr(
        client, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    )
    monkeypatch.setattr(client, "VOICES_LOADING_WAIT_S", 3.0)
    busy = {"/speakers": 3, "/clones": 1}
    calls: list[str] = []

    def get(url: str, **_: object):  # noqa: ANN202
        path = "/" + url.rsplit("/", 1)[1]
        calls.append(path)
        if busy[path]:
            busy[path] -= 1
            raise urllib.error.HTTPError(url, 503, "loading", None, None)
        body = {"speakers": [{"id": "Ana"}]} if path == "/speakers" else {"clones": [{"companion_id": "Sam"}]}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(client, "open_http", get)
    assert [v["name"] for v in client._http_voices("http://tts.test/synthesise") or []] == ["speaker:Ana", "clone:Sam"]
    assert busy == {"/speakers": 0, "/clones": 0}
    assert calls.count("/clones") == 2
