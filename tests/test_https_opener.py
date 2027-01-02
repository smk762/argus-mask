"""Tests for scripts/https_opener.py redirect handling."""

from __future__ import annotations

import io
import sys
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from https_opener import https_opener  # noqa: E402


class _FakeHttps(urllib.request.HTTPSHandler):
    handler_order = 100

    def __init__(self, responses: dict[str, tuple[int, dict[str, str], bytes]]) -> None:
        super().__init__()
        self._responses = responses
        self.seen: list[str] = []

    def https_open(self, req: urllib.request.Request):  # noqa: ANN201
        url = req.full_url
        self.seen.append(url)
        code, hdrs, body = self._responses[url]
        headers = Message()
        for k, v in hdrs.items():
            headers[k] = v
        resp = urllib.request.addinfourl(io.BytesIO(body), headers, url, code=code)
        resp.msg = "Found" if 300 <= code < 400 else "OK"
        return resp


def test_https_opener_follows_https_redirects_and_refuses_http() -> None:
    fake = _FakeHttps(
        {
            "https://example.org/start": (302, {"Location": "https://cdn.example.org/final"}, b""),
            "https://cdn.example.org/final": (200, {}, b"ok"),
            "https://example.org/downgrade": (302, {"Location": "http://cdn.example.org/plain"}, b""),
        }
    )
    opener = https_opener(fake)
    with opener.open("https://example.org/start") as resp:
        assert resp.read() == b"ok"
    assert fake.seen == ["https://example.org/start", "https://cdn.example.org/final"]

    with pytest.raises(urllib.error.HTTPError, match="https only"):
        opener.open("https://example.org/downgrade")


def test_caller_https_and_proxy_handlers_replace_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller-supplied HTTPSHandler or ProxyHandler with default handler_order must not be shadowed."""

    class _DefaultOrderHttps(urllib.request.HTTPSHandler):
        def __init__(self) -> None:
            super().__init__()
            self.called = False

        def https_open(self, req: urllib.request.Request):  # noqa: ANN201
            self.called = True
            resp = urllib.request.addinfourl(io.BytesIO(b"custom"), Message(), req.full_url, code=200)
            resp.msg = "OK"
            return resp

    monkeypatch.setenv("https_proxy", "http://env-proxy.example:3128")
    custom_https = _DefaultOrderHttps()
    custom_proxy = urllib.request.ProxyHandler({"https": "http://custom-proxy.example:3128"})
    opener = https_opener(custom_https, custom_proxy)

    assert [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)] == [custom_https]
    assert [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)] == [custom_proxy]
    with opener.open("https://example.org/check") as resp:
        assert resp.read() == b"custom"
    assert custom_https.called is True
