"""Shared fixtures."""

import os
from typing import Any

import fastapi.testclient as _fastapi_testclient
import pytest
import starlette.testclient as _starlette_testclient
from hypothesis import settings as _hyp

# The server refuses a DNS Host (ADR 0012). Starlette's default Host, "testserver", is one; a test that needs a name
# passes base_url or a Host header itself.
_TestClient = _starlette_testclient.TestClient


class _LoopbackTestClient(_TestClient):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("base_url", "http://127.0.0.1")
        super().__init__(*args, **kwargs)


_starlette_testclient.TestClient = _fastapi_testclient.TestClient = _LoopbackTestClient  # type: ignore[misc]

# Property tests (hypothesis): CI runs a fixed set of examples, so a red run is the same run on a re-try and a
# green one doesn't hide a flake behind luck; a local run explores new ones. HYPOTHESIS_PROFILE=deep hunts
# (thousands of examples per test) when a reader of outside input or a record's rules change.
_hyp.register_profile("ci", derandomize=True, deadline=None, print_blob=True, database=None)
_hyp.register_profile("dev", deadline=None)
_hyp.register_profile("deep", deadline=None, max_examples=3000)
_hyp.load_profile(os.environ.get("HYPOTHESIS_PROFILE") or ("ci" if os.environ.get("CI") else "dev"))

# The suite-wide peer names mask falls back to (cortex's peers): a developer's shell may export them.
SUITE_PEERS = ("ARGUS_OCR_URL", "ARGUS_CURATOR_URL", "ARGUS_DARKROOM_URL", "ARGUS_XTTS_URL", "ARGUS_GROK_URL")


@pytest.fixture(autouse=True)
def _gpu_broker_unset(monkeypatch):
    """A developer's ARGUS_GPU_BROKER_URL alone selects the broker (cortex 0.15): keep tests off a live iris.
    Their suite file (cortex 0.16's settings) and suite-wide peer URLs are never read either."""
    monkeypatch.setenv("ARGUS_ENV_FILE", "off")
    for name in (
        "ARGUS_GPU_COORDINATOR",
        "ARGUS_GPU_BROKER_URL",
        "ARGUS_GPU_TENANT_MANIFEST",
        "ARGUS_GPU_TENANT",
        "ARGUS_PEER",
        "ARGUS_BUILD",
        *SUITE_PEERS,
        # Peer service tokens (cortex ADR-0012) and the plain-http allow-list: a shell may export them too.
        *(name.replace("_URL", "_API_TOKEN") for name in SUITE_PEERS),
        "ARGUS_PLAIN_HTTP_KEY_HOSTS",
        "ECHO_API_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _replies_list_every_field(monkeypatch):
    """An editor route that answers with a field its model (editor/replies.py) does not list fails the test."""
    from argus_mask.editor.replies import Reply

    monkeypatch.setattr(Reply, "strict", True)
