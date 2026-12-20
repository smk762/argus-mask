"""The a2f driver's own edges: its health probe and a stream that fails while it opens."""

from __future__ import annotations

import asyncio

import pytest
import websockets
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from argus_mask.drivers import DriverError
from argus_mask.drivers.a2f import A2FDriver, A2FSession
from tests.helpers import fake_a2f, live_server


def test_the_health_probe_does_not_follow_a_redirect() -> None:
    with fake_a2f() as healthy:
        app = FastAPI()

        @app.get("/health")
        def health() -> RedirectResponse:
            return RedirectResponse(f"{healthy}/health", status_code=307)

        with live_server(app) as url:
            why = asyncio.run(A2FDriver(url).check())
    assert why is not None and "does not answer" in why


class FakeSocket:
    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.closed = False

    async def send(self, _message: object) -> None:
        raise self.error

    async def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        (ConnectionResetError("reset by peer"), DriverError),
        (asyncio.CancelledError(), asyncio.CancelledError),
    ],
)
def test_a_handshake_that_fails_closes_its_socket(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, raised: type[BaseException]
) -> None:
    socket = FakeSocket(error)

    async def connect(*_args: object, **_kwargs: object) -> FakeSocket:
        return socket

    monkeypatch.setattr(websockets, "connect", connect)
    with pytest.raises(raised):
        asyncio.run(A2FDriver("http://127.0.0.1:9").open(30))
    assert socket.closed


@pytest.mark.parametrize("weight", ["x", None, [0.5], {"v": 0.5}, True])
def test_a_weight_that_is_not_a_number_is_a_driver_error(weight: object) -> None:
    """perform() turns only a DriverError into a clean stream failure: a bad weight must not surface as anything else."""
    session = A2FSession(object(), [0, 1], fps=30)
    with pytest.raises(DriverError, match="not a number"):
        session._frame({"i": 0, "weights": [0.1, weight]})
    assert session._frame({"i": 0, "weights": [0.25, 1]})[:2].tolist() == [0.25, 1.0]


@pytest.mark.parametrize(("token", "sent"), [("s3cret", {"Authorization": "Bearer s3cret"}), ("", None)])
def test_the_driver_sends_the_servers_token(monkeypatch: pytest.MonkeyPatch, token: str, sent: object) -> None:
    seen: dict = {}

    async def connect(*_args: object, **kwargs: object) -> FakeSocket:
        seen.update(kwargs)
        return FakeSocket(ConnectionResetError("reset by peer"))

    monkeypatch.setattr(websockets, "connect", connect)
    with pytest.raises(DriverError):
        asyncio.run(A2FDriver("http://127.0.0.1:9", token).open(30))
    assert seen["additional_headers"] == sent


def test_a_token_is_not_sent_in_clear_off_this_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Loopback may carry the token (it never leaves the host). Another host on http may not, unless asked."""
    seen: dict = {}

    async def connect(*_args: object, **kwargs: object) -> FakeSocket:
        seen.update(kwargs)
        return FakeSocket(ConnectionResetError("reset by peer"))

    monkeypatch.setattr(websockets, "connect", connect)
    monkeypatch.delenv("ARGUS_MASK_A2F_INSECURE_TOKEN", raising=False)
    driver = A2FDriver("http://10.0.0.8:8112", "s3cret")
    with pytest.raises(DriverError, match="in clear"):
        asyncio.run(driver.open(30))
    assert seen == {}
    assert "in clear" in (asyncio.run(driver.check()) or "")
    monkeypatch.setenv("ARGUS_MASK_A2F_INSECURE_TOKEN", "1")
    with pytest.raises(DriverError, match="reset by peer"):
        asyncio.run(driver.open(30))
    assert seen["additional_headers"] == {"Authorization": "Bearer s3cret"}


def test_the_token_comes_from_the_environment_and_stays_out_of_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    from argus_mask.config import Settings  # noqa: PLC0415
    from argus_mask.drivers import build_driver  # noqa: PLC0415

    monkeypatch.setenv("ARGUS_MASK_A2F_TOKEN", "s3cret")
    cfg = Settings.from_env()
    assert cfg.a2f_token == "s3cret"
    assert "s3cret" not in repr(cfg)
    assert build_driver("a2f", a2f_url="http://127.0.0.1:9", a2f_token=cfg.a2f_token)._token == "s3cret"
