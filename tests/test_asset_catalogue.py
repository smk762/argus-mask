"""scripts/make_asset_catalogue.py: a refresh never loses what the catalogue already knows to a page or HEAD that
fails once, and reads a source link whatever else its rel says."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "make_asset_catalogue_t", Path(__file__).resolve().parent.parent / "scripts" / "make_asset_catalogue.py"
)
cat = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cat)

ZIP = "https://files.makehumancommunity.org/asset_packs/hair09/hair09_ccby.zip"
PAGE = f"""<html><body><main><article class="default">
<p>Buns: <a href="{ZIP}" rel="external">mirror1</a>, <a href="{ZIP}" rel="external">mirror2</a> (12 mb)</p>
<table><thead><tr><th>Asset type</th><th>Asset name</th><th>Author</th><th>Source</th><th>License</th></tr></thead>
<tbody><tr><td>hair</td><td>neat_bun</td><td>Some One</td>
<td><a href="http://www.makehumancommunity.org/node/1" rel="noopener external">asset repo</a></td><td>CC-BY</td></tr>
</tbody></table></article></main></body></html>"""
KNOWN = {"id": "hair09", "urls": [ZIP], "bytes": 1234, "sha256": "a" * 64, "assets": []}


def _run(monkeypatch, out: Path, *args: str, page: str = PAGE, size: int | None = 1234) -> list[dict]:
    monkeypatch.setattr(cat, "fetch", lambda url: page.encode())
    monkeypatch.setattr(cat, "pack_ids", lambda: ["hair09"])
    monkeypatch.setattr(cat, "head_size", lambda url: size)
    monkeypatch.setattr(cat, "sha256_of", lambda url: pytest.fail("nothing is hashed here"))
    assert cat.main(["--out", str(out), *args]) == 0
    return json.loads(out.read_text())["packs"]


def test_a_source_link_is_read_whatever_else_its_rel_says(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cat, "fetch", lambda url: PAGE.encode())
    [asset] = cat.read_pack("hair09")["assets"]
    assert asset["source"] == "http://www.makehumancommunity.org/node/1"


def test_a_failed_head_under_no_hash_keeps_the_known_size_and_hash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "catalogue.json"
    out.write_text(json.dumps({"packs": [KNOWN]}))
    [pack] = _run(monkeypatch, out, "--no-hash", size=None)
    assert pack["bytes"] == 1234 and pack["sha256"] == "a" * 64


def test_a_pack_whose_page_lacks_its_zip_once_keeps_its_entry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    out = tmp_path / "catalogue.json"
    out.write_text(json.dumps({"packs": [KNOWN]}))
    assert _run(monkeypatch, out, "--no-hash", page="<html><article><p>down for now</p></article></html>") == [KNOWN]
    # A pack the catalogue never had is still skipped.
    out.write_text(json.dumps({"packs": []}))
    assert _run(monkeypatch, out, "--no-hash", page="<html></html>") == []


def test_a_pack_never_hashed_is_hashed_on_a_full_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    out = tmp_path / "catalogue.json"
    out.write_text(json.dumps({"packs": [{**KNOWN, "sha256": None}]}))
    monkeypatch.setattr(cat, "fetch", lambda url: PAGE.encode())
    monkeypatch.setattr(cat, "pack_ids", lambda: ["hair09"])
    monkeypatch.setattr(cat, "head_size", lambda url: 1234)
    monkeypatch.setattr(cat, "sha256_of", lambda url: ("b" * 64, 1234))
    assert cat.main(["--out", str(out)]) == 0
    assert json.loads(out.read_text())["packs"][0]["sha256"] == "b" * 64


def test_a_write_cut_short_leaves_the_old_catalogue(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    out = tmp_path / "catalogue.json"
    out.write_text(before := json.dumps({"packs": [KNOWN]}))

    def full(self, *args, **kwargs):  # the disk fills part-way through the file
        self.write_bytes(b'{"pa')
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(OSError, match="disk full"):
        _run(monkeypatch, out, "--no-hash")
    monkeypatch.undo()
    assert out.read_text() == before


def _redirecting(monkeypatch: pytest.MonkeyPatch, to: str) -> list[str]:
    """urllib's http, https and ftp handlers stubbed: the pack zip answers 302 to *to*, anything else 200 with what
    must never be read. Returns the URLs fetched after the redirect."""
    import email.message
    import io
    import urllib.request
    import urllib.response

    followed: list[str] = []

    def answer(_handler: object, req: urllib.request.Request) -> urllib.response.addinfourl:
        headers = email.message.Message()
        if req.full_url == ZIP:
            headers["Location"] = to
            reply = urllib.response.addinfourl(io.BytesIO(b""), headers, req.full_url, code=302)
            reply.msg = "Found"
            return reply
        followed.append(req.full_url)
        reply = urllib.response.addinfourl(io.BytesIO(b"what the redirect reached"), headers, req.full_url, code=200)
        reply.msg = "OK"
        return reply

    for handler, method in (
        (urllib.request.HTTPSHandler, "https_open"),
        (urllib.request.HTTPHandler, "http_open"),
        (urllib.request.FTPHandler, "ftp_open"),
    ):
        monkeypatch.setattr(handler, method, answer)
    monkeypatch.setattr(cat, "PAUSE_S", 0)
    return followed


@pytest.mark.parametrize(
    "to",
    [
        "http://files.makehumancommunity.org/asset_packs/hair09/hair09_ccby.zip",  # downgraded to http
        "https://169.254.169.254/latest/meta-data/",  # off the community's hosts
        "https://files.makehumancommunity.org.example/hair09.zip",
        "ftp://files.makehumancommunity.org/hair09.zip",  # urllib's own handler follows ftp:
    ],
)
def test_a_redirect_off_https_or_off_the_communitys_hosts_is_never_followed(
    monkeypatch: pytest.MonkeyPatch, to: str
) -> None:
    """A page or mirror that redirects to http, another host or ftp: refused before the redirect is fetched."""
    followed = _redirecting(monkeypatch, to)
    with pytest.raises(ValueError, match="is not https on"):
        cat.fetch(ZIP, tries=1)
    assert followed == []


def test_a_redirect_between_the_communitys_hosts_is_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    moved = "https://files2.makehumancommunity.org/asset_packs/hair09/hair09_ccby.zip"
    followed = _redirecting(monkeypatch, moved)
    assert cat.fetch(ZIP, tries=1) == b"what the redirect reached"
    assert followed == [moved]


@pytest.mark.parametrize("scheme", ["file", "ftp", "data"])
def test_the_catalogue_opener_opens_nothing_but_https(scheme: str, tmp_path: Path) -> None:
    """build_opener's handlers read file:, ftp: and data: too: a redirect checked late must find nothing to open."""
    import urllib.error  # noqa: PLC0415

    secret = tmp_path / "secret"
    secret.write_text("not a page")
    url = {"file": secret.as_uri(), "ftp": "ftp://127.0.0.1:9/pack.zip", "data": "data:,not-a-page"}[scheme]
    with pytest.raises(urllib.error.URLError, match="unknown url type"):
        cat._OPENER.open(url, timeout=1)


@pytest.mark.parametrize(
    ("sent", "size"), [("1234", 1234), ("\u00b2", None), ("\u2460", None), ("", None), ("12 ", None)]
)
def test_a_content_length_that_is_not_ascii_digits_is_no_size(monkeypatch: pytest.MonkeyPatch, sent, size) -> None:
    """http.client reads header bytes as latin-1, so a server can send a digit int() refuses: no size, not a crash."""
    import contextlib  # noqa: PLC0415
    import types  # noqa: PLC0415

    reply = types.SimpleNamespace(headers={"Content-Length": sent})
    monkeypatch.setattr(cat._OPENER, "open", lambda req, timeout: contextlib.nullcontext(reply))
    assert cat.head_size(ZIP) == size


def test_a_fetch_asked_for_no_tries_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cat._OPENER, "open", lambda req, timeout: pytest.fail("nothing is fetched"))
    for tries in (0, -1):
        with pytest.raises(ValueError, match=f"tries is {tries}: give 1 or more"):
            cat.fetch(ZIP, tries=tries)


@pytest.mark.parametrize("code", [403, 404])
def test_fetch_does_not_retry_4xx_errors(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    import urllib.error  # noqa: PLC0415

    calls = 0
    sleeps: list[float] = []

    def fail(req, timeout):  # noqa: ANN001, ANN202
        nonlocal calls
        calls += 1
        raise urllib.error.HTTPError(req.full_url, code, "err", None, None)

    monkeypatch.setattr(cat._OPENER, "open", fail)
    monkeypatch.setattr(cat.time, "sleep", sleeps.append)
    with pytest.raises(urllib.error.HTTPError):
        cat.fetch(ZIP, tries=4)
    assert calls == 1
    assert sleeps == [cat.PAUSE_S]


@pytest.mark.parametrize("code", [408, 425, 429, 503])
def test_fetch_retries_errors_that_pass(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415

    calls = 0

    def flaky(req, timeout):  # noqa: ANN001, ANN202
        nonlocal calls
        calls += 1
        if calls == 1:
            raise urllib.error.HTTPError(req.full_url, code, "busy", None, None)
        return contextlib.nullcontext(io.BytesIO(b"ok"))

    monkeypatch.setattr(cat._OPENER, "open", flaky)
    monkeypatch.setattr(cat.time, "sleep", lambda _s: None)
    assert cat.fetch(ZIP, tries=3) == b"ok"
    assert calls == 2
