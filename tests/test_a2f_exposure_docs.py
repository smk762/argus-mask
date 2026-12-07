"""What the docs promise about who can reach the Audio2Face server: no more than its code and compose give."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_a2f_readme_does_not_pass_the_origin_check_off_as_access_control() -> None:
    readme = (ROOT / "a2f" / "README.md").read_text(encoding="utf-8")
    assert "There is no authentication" in readme
    assert "guards against browser hijacking only" in readme and "any other client simply sends no `Origin`" in readme
    assert "`-p 8110:8110` puts the GPU on every network the host is on" in readme


def test_the_lease_adr_names_the_topologies_where_the_broker_reaches_a2f() -> None:
    adr = next((ROOT / "docs" / "adr").glob("0008-*.md")).read_text(encoding="utf-8")
    assert "**Broker on the a2f host**" in adr and "**Broker on another host**" in adr
    assert "`A2F_PUBLISH`" in adr and "never `0.0.0.0`" in adr
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert '"${A2F_PUBLISH:-127.0.0.1:8110}:8110"' in compose  # the knob the ADR names is the one compose has
