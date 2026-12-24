"""argus_mask.web: every URL mask opens is http(s), as asked and on every redirect. urllib's own opener also reads
``file:`` and ``data:``, and follows a redirect to ``ftp:``; each service client here is checked against a server
that redirects every request to an ``ftp:`` trap, which must never be reached."""

from __future__ import annotations

import contextlib
import socket
import threading
import urllib.error
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from argus_mask import backgrounds, client, record
from argus_mask.editor import app as editor_app
from argus_mask.editor.curator import CuratorClient


@pytest.fixture
def web():  # noqa: ANN201 - the module
    """argus_mask.web, imported here, not at the top: this file must load on a tree without it, where its tests of
    each service client show the redirect being followed."""
    from argus_mask import web  # noqa: PLC0415

    return web


@contextmanager
def ftp_trap() -> Iterator[tuple[str, list[int]]]:
    """An ``ftp:`` URL on a socket that counts who connects (and hangs up on them at once)."""
    hits: list[int] = []
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    sock.settimeout(0.2)
    done = threading.Event()

    def accept() -> None:
        while not done.is_set():
            try:
                conn, _ = sock.accept()
            except TimeoutError:
                continue
            hits.append(1)
            conn.close()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield f"ftp://127.0.0.1:{sock.getsockname()[1]}/secret", hits
    finally:
        done.set()
        thread.join(2)
        sock.close()


@pytest.fixture
def asked() -> list[str]:
    """The requests the redirecting server got, so a test can tell its client got as far as asking."""
    return []


@pytest.fixture
def redirect_to_ftp(asked: list[str]) -> Iterator[tuple[str, list[int]]]:
    """An http server that answers every request with a 302 to the ftp trap: (its base URL, the trap's hits)."""
    with ftp_trap() as (target, hits):

        class Redirect(BaseHTTPRequestHandler):
            def _send(self) -> None:
                asked.append(f"{self.command} {self.path}")
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = do_HEAD = do_DELETE = _send

            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}", hits
        finally:
            server.shutdown()
            server.server_close()


@pytest.mark.parametrize("url", ["file:///etc/hostname", "ftp://127.0.0.1/x", "data:,secret", "127.0.0.1:8109"])
def test_open_http_refuses_any_scheme_but_http_before_opening(web, url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[object] = []
    monkeypatch.setattr(web.OPENER, "open", lambda *a, **k: opened.append((a, k)))
    with pytest.raises(web.NotHttp, match="not an http"):
        web.open_http(url, timeout=1)
    assert opened == []


@pytest.mark.parametrize("url", ["file:///etc/hostname", "data:,secret", "ftp://127.0.0.1:9/x"])
def test_the_opener_itself_opens_no_other_scheme(web, url: str) -> None:
    """Even handed a URL directly, no file:, data: or ftp: handler is there to read it."""
    with pytest.raises(urllib.error.URLError, match="unknown url type"):
        web.OPENER.open(url, timeout=1)


def test_a_redirect_to_ftp_is_not_followed(web, redirect_to_ftp) -> None:
    base, hits = redirect_to_ftp
    with pytest.raises(urllib.error.URLError, match="unknown url type"):
        web.open_http(f"{base}/x", timeout=5)
    assert hits == []


def test_a_handler_given_replaces_the_default_it_subclasses(web) -> None:
    class Mine(urllib.request.HTTPRedirectHandler):
        pass

    opener = web.http_opener(Mine())
    redirects = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
    assert [type(h) for h in redirects] == [Mine]
    assert not any(isinstance(h, urllib.request.FileHandler | urllib.request.FTPHandler) for h in opener.handlers)


def test_proxies_from_the_environment_are_kept_for_http_only(web, monkeypatch) -> None:
    for name in ("http_proxy", "https_proxy", "ftp_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("http_proxy", "http://proxy.test:3128")
    monkeypatch.setenv("ftp_proxy", "http://proxy.test:3128")
    (proxy,) = [h for h in web.http_opener().handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert proxy.proxies == {"http": "http://proxy.test:3128"}


def _swallow(call: Callable[[], object]) -> None:
    """Each client reports a failed request in its own way (an error, a refusal, None): what counts is the trap."""
    with contextlib.suppress(Exception):  # the assertion is on the trap, not on how the client words it
        call()


SITES: dict[str, Callable[[str], object]] = {
    "darkroom": lambda base: backgrounds.Darkroom(base, busy_timeout=0)._call("GET", "/health"),
    "record video check": lambda base: record.video_refusal(base, "someone"),
    "record scene check": lambda base: record.scene_refusal(base, "a-plate"),
    "tts health": lambda base: client.tts_health(f"{base}/synthesise"),
    "tts voices": lambda base: client._http_voices(f"{base}/synthesise"),
    "editor server_get": lambda base: editor_app.server_get(base, "/health"),
    "curator": lambda base: CuratorClient(base, timeout=5).age(b"\x89PNG\r\n\x1a\n"),
}


@pytest.mark.parametrize("site", sorted(SITES))
def test_no_service_client_follows_a_redirect_to_ftp(redirect_to_ftp, site: str) -> None:
    base, hits = redirect_to_ftp
    _swallow(lambda: SITES[site](base))
    assert hits == [], f"{site} followed a redirect to ftp:"


def test_lam_portraits_follow_no_redirect_to_ftp(redirect_to_ftp, asked, monkeypatch, tmp_path: Path) -> None:
    import sys  # noqa: PLC0415

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "lam"))
    sys.modules.pop("portraits", None)
    import portraits  # noqa: PLC0415 - lam/ is on the path only here

    try:
        base, hits = redirect_to_ftp
        with pytest.raises(portraits.DarkroomError, match="unknown url type"):
            portraits.generate(base, "a prompt", 1, 64, 64, "default")
        with pytest.raises(portraits.DarkroomError, match="unknown url type"):
            portraits.save(base, 1, {"id": "r1", "image": {"sha256": "0" * 64}}, tmp_path)
        assert [a.split()[0] for a in asked] == ["POST", "GET"], asked
        assert hits == []
    finally:
        sys.modules.pop("portraits", None)


def test_explicit_port_zero_is_not_treated_as_default_port() -> None:
    import urllib.parse  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    from argus_mask import client  # noqa: PLC0415

    assert client._effective_port(urllib.parse.urlsplit("http://tts.example:0/x")) is None
    assert client._effective_port(urllib.parse.urlsplit("https://tts.example:0/x")) is None
    req = urllib.request.Request("http://tts.example/clones/v")  # noqa: S310
    with pytest.raises(client.ClientError, match="redirected"):
        client._SameHostRedirects().redirect_request(req, None, 302, "Found", {}, "http://tts.example:0/clones/v")
