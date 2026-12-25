"""What the docs promise about who can reach the Audio2Face server: no more than its code and compose give."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest
from argus_cortex.service import ServiceHealth

from argus_mask.declared import A2F_INSECURE_TOKEN

ROOT = Path(__file__).resolve().parents[1]

# A sentence is about the a2f Origin check when it names both, in any case ("origin", "A2F").
_ABOUT_ORIGIN = re.compile(r"\borigin\b", re.I)
_ABOUT_A2F = re.compile(r"a2f|audio2face|\bgpu\b|/drive", re.I)
# What the check must never be called. "\bsecur" leaves "insecure" alone: that is a warning, not a claim.
_CLAIM = re.compile(r"authenticat|access control|\bsecur|protect|only trusted|unauthori[sz]ed", re.I)
# A claim with one of these before it in its own clause is denied, not made: "is not access control".
_NEGATION = re.compile(r"\b(?:not|no|never|nor|without|cannot|isn't|doesn't|aren't|don't)\b", re.I)


# Where one claim ends and another begins: punctuation and the words that join or turn a sentence.
_CLAUSES = re.compile(r"[,;:]|\b(?:and|but|yet|while|though|although|whereas)\b", re.I)


def _oversells(sentence: str) -> bool:
    """Whether *sentence* calls the a2f Origin check authentication, access control or protection. Each clause is
    judged on its own, so "it is not authentication; it protects the GPU" is still caught."""
    if not (_ABOUT_ORIGIN.search(sentence) and _ABOUT_A2F.search(sentence)):
        return False
    for clause in _CLAUSES.split(sentence):
        for claim in _CLAIM.finditer(clause):
            if not _NEGATION.search(clause[: claim.start()]):
                return True
    return False


@pytest.mark.parametrize(
    "sentence",
    [
        "The origin check means only trusted A2F clients can connect.",
        "The Origin check on /drive protects the GPU from other hosts.",
        "Checking the Origin header secures the a2f port.",
        "The Origin check is not a firewall; it protects the GPU all the same.",
        "The Origin check on the a2f port is not authentication or access control, though it protects the GPU.",
        "The Origin check on the a2f port is not access control, yet it protects the GPU.",
        "The Origin check on /drive is not authentication But it Protects the GPU.",
    ],
)
def test_a_sentence_that_oversells_the_origin_check_is_caught(sentence: str) -> None:
    assert _oversells(sentence)


@pytest.mark.parametrize(
    "sentence",
    [
        "The Origin check on the GPU endpoint is not authentication or access control.",
        "Without a firewall, the Origin check leaves the a2f port insecure.",
        "The Origin check does not protect the GPU from anything but a browser.",
        "The viewer sets an Origin header; it needs no GPU.",
    ],
)
def test_an_honest_disclaimer_about_the_origin_check_passes(sentence: str) -> None:
    assert not _oversells(sentence)


def test_the_a2f_readme_does_not_pass_the_origin_check_off_as_access_control() -> None:
    readme = (ROOT / "a2f" / "README.md").read_text(encoding="utf-8")
    assert "There is no authentication on `/health`" in readme and "while the server has none set it refuses" in readme
    assert "guards against browser hijacking only" in readme and "any other client simply sends no `Origin`" in readme
    assert "`-p 8112:8112` puts the GPU on every network the host is on" in readme
    # No sentence about the Origin check calls it authentication, access control or protection, anywhere in the docs.
    for doc in (ROOT / "a2f" / "README.md", ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))):
        for sentence in re.split(r"(?<=[.!?])\s+|\n\s*\n", doc.read_text(encoding="utf-8")):
            assert not _oversells(sentence), f"{doc.relative_to(ROOT)}: {sentence.strip()}"


def test_the_docs_say_how_to_reach_a2f_from_another_machine_without_a_token_in_the_clear() -> None:
    """The server has no TLS, and the driver refuses to send the token in the clear off this machine: the docs name
    TLS in front as the way, and the switch by the name the driver reads."""
    driver = (ROOT / "src" / "argus_mask" / "drivers" / "a2f.py").read_text(encoding="utf-8")
    switch = "ARGUS_MASK_A2F_INSECURE_TOKEN"
    assert A2F_INSECURE_TOKEN.name == switch and 'A2F_INSECURE_TOKEN.get() == "1"' in driver
    readme = (ROOT / "a2f" / "README.md").read_text(encoding="utf-8")
    remote = readme.split("### From another machine", 1)[1].split("\n## ", 1)[0]
    assert "it has no TLS of its own" in remote and "reverse proxy" in remote and "https://" in remote
    assert f"`{switch}=1`" in remote and f"Do not set `{switch}` for a plain LAN or the internet" in remote
    assert f"| `{switch}` |" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_origin_check_refuses_a_browser_and_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    """What the README says the Origin check does, the code does: a socket a page opens is refused, even with the
    token; a client that sends no Origin (any non-browser) passes it, and only the token is between it and the GPU."""
    monkeypatch.setenv("A2F_TOKEN", "s3cret")
    spec = importlib.util.spec_from_file_location("a2f_server_docs", ROOT / "a2f" / "server.py")
    assert spec is not None and spec.loader is not None
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    from websockets.datastructures import Headers
    from websockets.http11 import Request

    a2f = server.Server(server.Config())
    token = {"Authorization": "Bearer s3cret"}
    page = a2f.process_request(None, Request("/drive", Headers({"Origin": "https://example.org", **token})))
    assert page is not None and page.status_code == 403
    assert a2f.process_request(None, Request("/drive", Headers(token))) is None


def test_the_lease_adr_names_the_topologies_where_the_broker_reaches_a2f() -> None:
    adr = next((ROOT / "docs" / "adr").glob("0008-*.md")).read_text(encoding="utf-8")
    assert "**Broker on the a2f host**" in adr and "**Broker on another host**" in adr
    assert "`A2F_PUBLISH`" in adr and "never `0.0.0.0`" in adr
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert '"${A2F_PUBLISH:-127.0.0.1:8112}:8112"' in compose  # the knob the ADR names is the one compose has


def test_with_a2f_token_set_the_drive_socket_needs_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A2F_TOKEN is the access control the Origin check is not: a client without it never reaches the GPU."""
    spec = importlib.util.spec_from_file_location("a2f_server_token", ROOT / "a2f" / "server.py")
    assert spec is not None and spec.loader is not None
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    from websockets.datastructures import Headers
    from websockets.http11 import Request

    monkeypatch.setenv("A2F_TOKEN", "s3cret")
    a2f = server.Server(server.Config())
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret"}):
        refused = a2f.process_request(None, Request("/drive", Headers(headers)))
        assert refused is not None and refused.status_code == 401, headers
        assert b"ARGUS_MASK_A2F_TOKEN" in refused.body
    assert a2f.process_request(None, Request("/drive", Headers({"Authorization": "Bearer s3cret"}))) is None
    health = a2f.process_request(None, Request("/health", Headers({})))
    assert health is not None and health.status_code == 200  # argus-iris reads it with no token


@pytest.mark.parametrize("token", [None, "", "  "])
def test_with_no_a2f_token_every_stream_is_refused_and_health_says_why(
    monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    """Unset fails closed: an open port is never an open GPU, and whoever reads /health (mask's driver) is told."""
    spec = importlib.util.spec_from_file_location("a2f_server_no_token", ROOT / "a2f" / "server.py")
    assert spec is not None and spec.loader is not None
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    from websockets.datastructures import Headers
    from websockets.http11 import Request

    if token is None:
        monkeypatch.delenv("A2F_TOKEN", raising=False)
    else:
        monkeypatch.setenv("A2F_TOKEN", token)
    a2f = server.Server(server.Config())
    for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer guess"}):
        refused = a2f.process_request(None, Request("/drive", Headers(headers)))
        assert refused is not None and refused.status_code == 503, headers
        assert b"A2F_TOKEN is not set" in refused.body and b"ARGUS_MASK_A2F_TOKEN" in refused.body
    health = a2f.process_request(None, Request("/health", Headers({})))
    assert health is not None and health.status_code == 200
    body = json.loads(health.body)
    assert body["ready"] is False and body["status"] == "degraded" and "A2F_TOKEN is not set" in body["reason"]
    ServiceHealth.model_validate(body)
