"""Curator's service token (cortex ADR-0012): sent on every curator call, to curator only, never in cleartext."""

from __future__ import annotations

import io
import json
import urllib.request
from urllib.error import HTTPError

import pytest

from argus_mask.editor import curator
from argus_mask.editor.curator import CuratorClient, CuratorError

TOKEN = "curator-test-token-0123456789"  # made up: never a real variable's value


class Recorder:
    """Curator's replies by the last path segment, and every request's method, path and headers."""

    def __init__(self, base: str, *, status: int | None = None) -> None:
        self.base, self.status = base, status
        self.seen: list[tuple[str, str, dict[str, str]]] = []

    def __call__(self, req: urllib.request.Request, timeout: float):  # noqa: ANN204
        path = req.full_url.removeprefix(self.base)
        self.seen.append((req.get_method(), path, dict(req.header_items())))
        if self.status is not None:
            raise HTTPError(req.full_url, self.status, "no", {}, io.BytesIO(b'{"detail":"Not authenticated"}'))
        replies = {"folder": {"scan_id": "s1"}, "select": {"rows": [{"rel_path": "f/c1.png", "keep_reason": ""}]}}
        replies["faces"] = {"faces": [{"age_estimate_years": 30, "bbox": [0, 0, 10, 10]}]}
        return io.BytesIO(json.dumps(replies.get(path.rsplit("/", 1)[-1], {})).encode())


def _everything(client: CuratorClient) -> None:
    client.face_source({"c1": b"\x89PNG\r\n\x1a\n"}, folder="mask-guided")
    client.age(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize("base", ["https://curator.example", "http://127.0.0.1:8101", "http://localhost:8101"])
def test_every_curator_call_carries_its_token(monkeypatch: pytest.MonkeyPatch, base: str) -> None:
    monkeypatch.setenv(curator.TOKEN_VAR, TOKEN)
    seen = Recorder(base)
    _everything(CuratorClient(base, opener=seen))
    asked = {(method, path.split("/")[1]) for method, path, _ in seen.seen}
    assert {("POST", "upload"), ("POST", "scan"), ("DELETE", "scan"), ("POST", "faces")} <= asked
    assert all(headers.get("Authorization") == f"Bearer {TOKEN}" for _, _, headers in seen.seen)


def test_no_token_set_sends_no_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(curator.TOKEN_VAR, raising=False)
    seen = Recorder("https://curator.example")
    _everything(CuratorClient("https://curator.example", opener=seen))
    assert seen.seen and all("Authorization" not in headers for _, _, headers in seen.seen)


def test_the_token_never_goes_over_plain_http_to_a_host_nobody_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(curator.TOKEN_VAR, TOKEN)
    monkeypatch.delenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", raising=False)
    seen = Recorder("http://curator.lan:8101")
    _everything(CuratorClient("http://curator.lan:8101", opener=seen))
    assert seen.seen and all("Authorization" not in headers for _, _, headers in seen.seen)
    monkeypatch.setenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", "curator.lan:8101")  # a host someone listed gets it
    listed = Recorder("http://curator.lan:8101")
    _everything(CuratorClient("http://curator.lan:8101", opener=listed))
    assert all(headers.get("Authorization") == f"Bearer {TOKEN}" for _, _, headers in listed.seen)


def test_the_token_is_never_in_the_clients_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(curator.TOKEN_VAR, TOKEN)
    assert TOKEN not in repr(CuratorClient("https://curator.example"))


@pytest.mark.parametrize(
    ("base", "token", "says"),
    [
        ("https://curator.example", TOKEN, "was refused"),
        ("http://curator.lan:8101", TOKEN, "was not sent"),
        ("https://curator.example", None, "is not set"),
    ],
)
def test_a_401_names_the_variable_and_what_to_do_never_the_token(
    monkeypatch: pytest.MonkeyPatch, base: str, token: str | None, says: str
) -> None:
    if token is None:
        monkeypatch.delenv(curator.TOKEN_VAR, raising=False)
    else:
        monkeypatch.setenv(curator.TOKEN_VAR, token)
    with pytest.raises(CuratorError, match=f"401.*{curator.TOKEN_VAR} {says}") as caught:
        CuratorClient(base, opener=Recorder(base, status=401)).age(b"\x89PNG\r\n\x1a\n")
    assert TOKEN not in str(caught.value)


def test_a_503_from_a_curator_with_no_token_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(curator.TOKEN_VAR, raising=False)
    with pytest.raises(CuratorError, match=f"503.*no {curator.TOKEN_VAR} of its own"):
        CuratorClient("https://c.example", opener=Recorder("https://c.example", status=503)).age(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize(
    ("asked", "told", "followed"),
    [
        ("https://curator.example/scan/folder", "https://curator.example/scan/folder/", True),
        ("http://127.0.0.1:8101/faces", "http://127.0.0.1:8101/faces/", True),
        ("https://curator.example/faces", "https://elsewhere.example/faces", False),
        ("https://curator.example/faces", "http://curator.example/faces", False),
        ("https://curator.example/faces", "ftp://curator.example/faces", False),
    ],
)
def test_a_redirect_is_followed_only_to_the_same_host_and_never_down_to_http(
    asked: str, told: str, followed: bool
) -> None:
    req = urllib.request.Request(asked, headers={"Authorization": f"Bearer {TOKEN}"})
    handler = curator._SameHostRedirects()
    if followed:
        assert handler.redirect_request(req, None, 307, "moved", {}, told) is not None
    else:
        with pytest.raises(CuratorError, match="not followed") as caught:
            handler.redirect_request(req, None, 307, "moved", {}, told)
        assert TOKEN not in str(caught.value)
