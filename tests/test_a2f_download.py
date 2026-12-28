"""a2f/server.py's model download: https to Hugging Face and its CDN only, on the first URL and every redirect."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import re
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
        server._download(url, tmp_path / "model.onnx", lambda *_: None, (1, "0" * 64))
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


class _Reply(io.BytesIO):
    """What the model opener hands back: a body, and headers with no Content-Length (a close-delimited reply)."""

    headers: dict[str, str] = {}  # noqa: RUF012


def _serve(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    monkeypatch.setattr(server._MODEL_OPENER, "open", lambda *_a, **_k: _Reply(body))


BODY = b"model bytes " * 1000
DIGEST = (len(BODY), hashlib.sha256(BODY).hexdigest())


@pytest.mark.parametrize(
    "body",
    [
        BODY[:-7],  # the connection closed early, and no Content-Length said how much was due
        BODY[:-1] + b"!",  # the right size, the wrong bytes
        BODY + b"more",  # longer than the pinned file
    ],
)
def test_a_download_that_does_not_match_its_pinned_digest_is_never_installed(
    body: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, body)
    with pytest.raises(OSError, match="cut short or changed on the way"):
        server._download(MODEL, tmp_path / "model.onnx", lambda *_: None, DIGEST)
    assert not list(tmp_path.iterdir())  # neither the model nor its .part


def test_a_download_that_matches_its_pinned_digest_is_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, BODY)
    seen: list[tuple[int, int]] = []
    server._download(MODEL, tmp_path / "model.onnx", lambda done, total: seen.append((done, total)), DIGEST)
    assert (tmp_path / "model.onnx").read_bytes() == BODY
    assert [p.name for p in tmp_path.iterdir()] == ["model.onnx"]
    assert seen[-1] == (len(BODY), len(BODY))  # progress has a total even with no Content-Length


def test_every_model_file_has_a_pinned_digest() -> None:
    for model in server.MODELS:
        assert set(server.MODEL_DIGESTS[model]) == set(server.MODEL_FILES), model
        for size, sha256 in server.MODEL_DIGESTS[model].values():
            assert size > 0
            assert re.fullmatch(r"[0-9a-f]{64}", sha256)


# A body whose SHA-256 starts with "00": it can be written with a prefix in place of the zeros, the same number in 64
# characters. A pin of any other digest would be refused as a plain mismatch, whatever its form.
ZEROS = next(b for b in (b"%d" % n for n in range(10_000)) if hashlib.sha256(b).hexdigest().startswith("00"))
ZEROS_SHA256 = hashlib.sha256(ZEROS).hexdigest()


@pytest.mark.parametrize(
    "sha256",
    [
        "0x" + ZEROS_SHA256[2:],
        "+" + ZEROS_SHA256[1:],
        "0_" + ZEROS_SHA256[2:],
        " " + ZEROS_SHA256[1:],
        ZEROS_SHA256 + "\n",
        ZEROS_SHA256[2:],
        ZEROS_SHA256.upper(),
    ],
    ids=["0x", "sign", "underscore", "space", "newline", "short", "upper case"],
)
def test_a_digest_that_is_not_lowercase_hex_is_refused_as_a_pin(
    sha256: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """int(x, 16) accepts a 0x prefix, a sign, underscores and surrounding space: none of those is a SHA-256 hex,
    so a pin written that way cannot match the file and the download is refused."""
    assert int(sha256, 16) == int(ZEROS_SHA256, 16) and sha256 != ZEROS_SHA256  # only the form is wrong
    monkeypatch.setattr(server._MODEL_OPENER, "open", lambda *a, **k: io.BytesIO(ZEROS))
    dest = tmp_path / "model.onnx"
    with pytest.raises(OSError, match=f"expected {len(ZEROS)} bytes with sha256"):
        server._download(MODEL, dest, lambda *_: None, (len(ZEROS), sha256))
    assert not dest.exists()
    server._download(MODEL, dest, lambda *_: None, (len(ZEROS), ZEROS_SHA256))  # and the right form is taken
    assert dest.read_bytes() == ZEROS


def test_a_model_json_write_cut_short_leaves_the_one_the_worker_loads(tmp_path: Path, monkeypatch) -> None:
    """The JSON goes in whole by a rename: a write that dies partway leaves the last good file, not half of one."""
    import json  # noqa: PLC0415

    monkeypatch.setenv("A2F_DATA", str(tmp_path))
    monkeypatch.setattr(server, "_gpu_name", lambda: "Test GPU")
    config = server.Config()
    model_dir = tmp_path / "models" / f"{config.repo.split('/')[-1]}@{config.revision[:12]}"
    model_dir.mkdir(parents=True)
    for name in server.MODEL_FILES:
        (model_dir / name).write_bytes(b"x")
    (model_dir / "network-b1-trtunknown-test-gpu.trt").write_bytes(b"engine")
    model_json = server.prepare(config, lambda _: None)
    good = json.loads(model_json.read_text())
    assert good["networkPath"] == "network-b1-trtunknown-test-gpu.trt"

    def cut_short(self: Path, data: str, *args: object, **kwargs: object) -> int:
        with self.open("w") as out:
            out.write(data[: len(data) // 2])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", cut_short)
    with pytest.raises(OSError, match="No space left"):
        server.prepare(config, lambda _: None)
    assert json.loads(model_json.read_text()) == good
    assert sorted(p.name for p in model_dir.glob("a2f-*")) == [model_json.name]  # and nothing half-written beside it
