"""Tests for CuratorClient._call resource handling."""

from __future__ import annotations

import contextlib
from unittest.mock import MagicMock
from urllib import error

from argus_mask.editor.curator import CuratorClient, CuratorError


def test_httperror_close_called_on_error() -> None:
    """When _call raises CuratorError from HTTPError, exc.close() must be called."""
    # Create a mock response that acts like an HTTPError with a close method
    mock_resp = MagicMock()
    mock_resp.read.return_value = b"server error"
    mock_resp.code = 500
    mock_resp.reason = "Internal Server Error"

    def opener_side_effect(req, timeout=None):
        # Return a context manager that raises HTTPError on __enter__
        ctx = MagicMock()
        ctx.__enter__ = MagicMock(
            side_effect=error.HTTPError(req.full_url, 500, "Internal Server Error", {}, mock_resp)
        )
        ctx.__exit__ = MagicMock(return_value=False)
        return ctx

    client = CuratorClient(url="http://localhost:8000", opener=opener_side_effect)

    with contextlib.suppress(CuratorError):
        client._call("GET", "/test", b"")

    # Verify that close() was called on the HTTPError's response
    mock_resp.close.assert_called_once()
