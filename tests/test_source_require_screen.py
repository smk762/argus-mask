"""The source socket enforces the same no-listener rule as POST /push."""

from __future__ import annotations

import json
import time

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from argus_mask.config import Settings
from argus_mask.server.app import create_app
from tests.helpers import make_face
from tests.test_server import drain

HELLO = json.dumps({"sample_rate": 24000, "channels": 1, "format": "f32le", "require_screen": True})
DETAIL = "no screen watching 'test-head' can be heard (see /health screens)"


@pytest.fixture
def client(tmp_path):
    make_face(tmp_path, "test-head")
    with TestClient(create_app(Settings(assets_dir=tmp_path))) as c:
        yield c


def _audio_ready(client) -> bool | None:
    screens = client.get("/health").json()["screens"].get("test-head", [])
    if not screens:
        return None
    return screens[0]["audio_ready"]


def _wait_audio(client, ready: bool) -> None:
    for _ in range(100):
        if _audio_ready(client) is ready:
            return
        time.sleep(0.01)
    raise AssertionError(client.get("/health").json()["screens"])


def _refused(client) -> None:
    with client.websocket_connect("/session/test-head/source") as source:
        source.send_text(HELLO)
        assert source.receive_json() == {"type": "error", "detail": DETAIL}
        with pytest.raises(WebSocketDisconnect) as closed:
            source.receive_json()
        assert closed.value.code == 1013
    assert client.get("/health").json()["live"] == []


def test_a_source_hello_requires_an_audible_screen(client) -> None:
    """require_screen on the hello is enforced at open: no audible screen, no speech.

    A screen that leaves after a caller's /health check is caught here, as /push catches one that
    leaves after its own readiness check.
    """
    _refused(client)  # nobody watching
    with client.websocket_connect("/session/test-head/view") as viewer:
        viewer.send_text(json.dumps({"type": "status", "audio": False}))
        _wait_audio(client, False)
        _refused(client)  # watching, but it cannot be heard
        viewer.send_text(json.dumps({"type": "status", "audio": True}))
        _wait_audio(client, True)
        with client.websocket_connect("/session/test-head/source") as source:
            source.send_text(HELLO)
            assert source.receive_json()["type"] == "ready"
            source.send_text(json.dumps({"type": "end"}))
            assert source.receive_json()["type"] == "done"
        drain(viewer)
    for _ in range(100):
        if _audio_ready(client) is None:
            break
        time.sleep(0.01)
    else:
        raise AssertionError("the screen was still listed after it left")
    _refused(client)  # the screen left between the readiness check and the hello
