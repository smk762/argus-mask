"""a2f/server.py's model download: https to Hugging Face and its CDN only, on the first URL and every redirect."""

from __future__ import annotations

import importlib.util
import urllib.request
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("a2f_server_dl", Path(__file__).parent.parent / "a2f" / "server.py")
server = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(server)

MODEL = "https://huggingface.co/nvidia/Audio2Face-3D-v3.0/resolve/main/model.onnx"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://huggingface.co/model.onnx",  # urllib's own redirect handler follows ftp:
        "http://cdn-lfs.huggingface.co/model.onnx",  # downgraded
        "https://169.254.169.254/latest/meta-data/",  # off Hugging Face
        "https://huggingface.co.example/model.onnx",
        "https://evilhf.co/model.onnx",
    ],
)
def test_a_redirect_off_hugging_face_or_off_https_is_refused(url: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not https on huggingface.co"):
        server._ModelRedirects().redirect_request(urllib.request.Request(MODEL), None, 302, "Found", {}, url)
    with pytest.raises(ValueError, match="not https on huggingface.co"):
        server._download(url, tmp_path / "model.onnx", lambda *_: None)
    assert not list(tmp_path.iterdir())
    assert any(isinstance(h, server._ModelRedirects) for h in server._MODEL_OPENER.handlers)


@pytest.mark.parametrize(
    "url", ["https://cdn-lfs.huggingface.co/repos/x/model.onnx", "https://cas-bridge.xethub.hf.co/xet/model.onnx"]
)
def test_a_redirect_to_hugging_faces_cdn_is_followed(url: str) -> None:
    followed = server._ModelRedirects().redirect_request(urllib.request.Request(MODEL), None, 302, "Found", {}, url)
    assert followed.full_url == url


@pytest.mark.parametrize("scheme", ["file", "ftp", "data"])
def test_the_model_opener_opens_nothing_but_https(scheme: str, tmp_path: Path) -> None:
    """build_opener's handlers read file:, ftp: and data: too: the model opener has only https to open with."""
    import urllib.error  # noqa: PLC0415

    secret = tmp_path / "secret"
    secret.write_text("not a model")
    url = {"file": secret.as_uri(), "ftp": "ftp://127.0.0.1:9/model.onnx", "data": "data:,not-a-model"}[scheme]
    with pytest.raises(urllib.error.URLError, match="unknown url type"):
        server._MODEL_OPENER.open(url, timeout=1)
