"""The editor's answers when what it talks to fails: the mask server, the TTS service, a recording."""

from __future__ import annotations

import asyncio
import socket
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from argus_mask import client
from argus_mask.editor import broadcast
from argus_mask.editor.app import server_get
from argus_mask.editor.broadcast import Broadcasts, RecordOptions
from tests.test_voice import speechlike
from tests.test_voices_page import check, make_body, voices_page  # noqa: F401 - the fixture


@contextmanager
def answering(reply: bytes):
    """A server that reads a request and answers *reply*, raw, then hangs up."""
    sock = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            with conn:
                conn.recv(65536)
                conn.sendall(reply)

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        sock.close()


@pytest.mark.parametrize(
    "reply",
    [
        b"NONSENSE\r\n\r\n",  # BadStatusLine
        b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{}",  # IncompleteRead
        b"HTTP/1.1 200 OK\r\nX: " + b"a" * 70_000 + b"\r\n\r\n",  # LineTooLong
    ],
)
def test_server_get_never_raises_on_a_broken_reply(reply: bytes) -> None:
    with answering(reply) as base:
        status, body, why = server_get(base, "/faces")
    assert status is None and body is None and why and base in why


@pytest.mark.parametrize("page", [b"<html>a proxy's page</html>", b"\xff\xfe not text"])
def test_a_server_that_answers_but_not_in_json_is_not_reported_as_down(page: bytes) -> None:
    """Something answers on that port, but not argus-mask: say so, not "start the server"."""
    reply = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(page) + page
    with answering(reply) as base:
        status, body, why = server_get(base, "/health")
    assert status is None and body is None
    assert why and f"{base}/health" in why and "not JSON" in why and "no argus-mask server answers" not in why


@pytest.mark.parametrize(
    "reply",
    [b"", b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{", b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\noops"],
    ids=["hung up", "cut short", "not JSON"],
)
def test_a_request_that_was_sent_and_not_answered_is_told_from_one_that_never_arrived(reply: bytes) -> None:
    """Only the first may have done what it asked: a clone whose answer was lost may be on the service."""
    with answering(reply) as base, pytest.raises(client.ReplyLost):
        client._http_call("POST", f"{base}/clone-voice", None, {}, 5)
    with socket.create_server(("127.0.0.1", 0)) as sock:
        port = sock.getsockname()[1]
    with pytest.raises(client.ClientError) as never:  # nothing listens there now: refused
        client._http_call("POST", f"http://127.0.0.1:{port}/clone-voice", None, {}, 5)
    assert not isinstance(never.value, client.ReplyLost)


def test_making_a_voice_when_the_tts_cannot_list_its_voices_is_a_502(voices_page, monkeypatch) -> None:  # noqa: F811
    def refused(tts: str) -> None:
        raise client.ClientError(f"the TTS service at {tts} does not answer")

    monkeypatch.setattr(client, "tts_health", lambda tts, **_: {"engine": "miso"})  # up, but its voice list fails
    monkeypatch.setattr(client, "tts_voices", refused)
    with voices_page("http://127.0.0.1:1/synthesise") as c:
        sha = check(c, speechlike())["sha"]
        reply = c.post("/voice/create", json=make_body(sha))
    assert reply.status_code == 502 and "does not answer" in reply.json()["detail"], reply.text


def test_two_recordings_started_in_the_same_second_keep_both_clips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broadcast.time, "strftime", lambda fmt, *a: "20260101-000000")

    async def record(base, face, out: Path, *, on_wait, **kw):  # noqa: ANN001, ANN003, ANN202
        on_wait()
        await asyncio.sleep(0)
        out.write_bytes(out.name.encode())
        return SimpleNamespace(header=SimpleNamespace(session_id="s"))

    monkeypatch.setattr(broadcast.recorder, "record", record)

    async def run(job):  # noqa: ANN001, ANN202
        await asyncio.sleep(0.05)  # the recorder is listening by now
        job.ready({"session_id": "s"})
        return {"frames": 1, "duration_ms": 10}

    async def both() -> list[broadcast.Job]:
        b = Broadcasts("http://127.0.0.1:1", tmp_path)
        jobs = []
        for _ in range(2):
            job = b._start("stock-01", "push", "x", b._recorded(run, "stock-01", RecordOptions()))
            await job.task
            jobs.append(job)
        return jobs

    first, second = asyncio.run(both())
    assert first.state == second.state == "done", (first.events, second.events)
    [a], [b] = first.files, second.files
    assert a != b
    assert (tmp_path / a).read_bytes() == a.encode() and (tmp_path / b).read_bytes() == b.encode()


def test_server_get_opens_only_http(tmp_path) -> None:  # noqa: ANN001
    """urllib also opens file:: a server address that is not http(s) is a reason, never a file read."""
    (tmp_path / "faces").write_text('{"leaked": true}')
    status, body, why = server_get(tmp_path.as_uri(), "/faces")
    assert status is None and body is None and "not an http(s) address" in why


def test_server_get_strips_a_trailing_slash_from_the_base(monkeypatch: pytest.MonkeyPatch) -> None:
    """`--server-url http://host:8000/` used to request `//health`, which many servers answer with 404.

    Python's own handler folds `//health` back to `/health`, so the request URL is checked before it is opened.
    """
    seen: list[str] = []

    class Reply:
        status = 200

        def read(self) -> bytes:
            return b'{"ok": true}'

        def __enter__(self) -> Reply:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    def fake_open(url: str, timeout: float) -> Reply:  # noqa: ARG001 - stands in for open_http
        seen.append(url)
        return Reply()

    monkeypatch.setattr("argus_mask.editor.app.open_http", fake_open)
    status, body, why = server_get("http://127.0.0.1:8000/", "/health")
    assert (status, body, why) == (200, {"ok": True}, None)
    assert seen == ["http://127.0.0.1:8000/health"]
