"""What the docs promise about who can reach the Audio2Face server: no more than its code and compose give."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_a2f_readme_does_not_pass_the_origin_check_off_as_access_control() -> None:
    readme = (ROOT / "a2f" / "README.md").read_text(encoding="utf-8")
    assert "There is no authentication" in readme
    assert "guards against browser hijacking only" in readme and "any other client simply sends no `Origin`" in readme
    assert "`-p 8110:8110` puts the GPU on every network the host is on" in readme
    # No sentence about the Origin check calls it authentication, access control or protection, anywhere in the docs.
    claim = re.compile(r"authenticat|access control|secur|protect|only trusted|unauthori[sz]ed", re.I)
    for doc in (ROOT / "a2f" / "README.md", ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))):
        for sentence in re.split(r"(?<=[.!?])\s+|\n\s*\n", doc.read_text(encoding="utf-8")):
            if "Origin" in sentence and re.search(r"a2f|Audio2Face|GPU|/drive", sentence):
                assert not claim.search(sentence), f"{doc.relative_to(ROOT)}: {sentence.strip()}"


def test_the_a2f_server_refuses_a_browser_and_nothing_else() -> None:
    """What the README says the Origin check does, the code does: a socket a page opens is refused; a client that
    sends no Origin (any non-browser) is let through. So it is a browser-hijacking guard, not access control."""
    spec = importlib.util.spec_from_file_location("a2f_server_docs", ROOT / "a2f" / "server.py")
    assert spec is not None and spec.loader is not None
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    from websockets.datastructures import Headers
    from websockets.http11 import Request

    a2f = server.Server(server.Config())
    page = a2f.process_request(None, Request("/drive", Headers({"Origin": "https://example.org"})))
    assert page is not None and page.status_code == 403
    assert a2f.process_request(None, Request("/drive", Headers({}))) is None  # no Origin, no credential: let in


def test_the_lease_adr_names_the_topologies_where_the_broker_reaches_a2f() -> None:
    adr = next((ROOT / "docs" / "adr").glob("0008-*.md")).read_text(encoding="utf-8")
    assert "**Broker on the a2f host**" in adr and "**Broker on another host**" in adr
    assert "`A2F_PUBLISH`" in adr and "never `0.0.0.0`" in adr
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert '"${A2F_PUBLISH:-127.0.0.1:8110}:8110"' in compose  # the knob the ADR names is the one compose has
