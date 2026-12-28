"""`record`: a session captured from the viewer socket, laid out as a take and a WAV, and rendered to a clip."""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import inspect
import json
import re
import shutil
import ssl
import subprocess
import urllib.error
import wave
from collections.abc import AsyncIterator
from pathlib import Path

import numpy as np
import pytest

from argus_mask import client, record
from argus_mask.config import Settings
from argus_mask.models import AudioFormat
from argus_mask.server.app import create_app
from argus_mask.take import read_take
from tests.helpers import live_server, make_face, tone


@pytest.fixture
def server(tmp_path: Path):
    make_face(tmp_path / "assets", "test-head")
    with live_server(create_app(Settings(assets_dir=tmp_path / "assets"))) as url:
        yield url


async def _push_after(url: str, delay: float, seconds: float, face: str = "test-head") -> dict:
    await asyncio.sleep(delay)
    pcm = tone(seconds, 16000)

    async def chunks():
        for start in range(0, pcm.size, 1600):
            yield pcm[start : start + 1600].astype("<f4").tobytes()

    return await client.send(url, face, AudioFormat(sample_rate=16000), chunks())


@contextlib.asynccontextmanager
async def _pushing(url: str, delay: float, seconds: float, face: str = "test-head") -> AsyncIterator[None]:
    """A push alongside the block: awaited when the block ends, and cancelled, never left pending with its error
    lost, when the block raises."""
    pushed = asyncio.create_task(_push_after(url, delay, seconds, face=face))
    try:
        yield
    except BaseException:
        pushed.cancel()
        with contextlib.suppress(BaseException):
            await pushed
        raise
    await pushed


def test_capture_keeps_the_next_whole_session(server) -> None:
    async def run():
        async with _pushing(server, 0.3, 1.0):
            captured = await record.capture(server, "test-head")
        return captured

    rec = asyncio.run(run())
    assert len(rec.frames) == 30 and rec.end is not None and rec.end.frames == 30
    assert [f.seq for f in rec.frames] == list(range(30))
    assert rec.audio and rec.audio[0][0] == 0.0 and sum(x.size for _, x in rec.audio) == 16000
    assert rec.duration_ms == pytest.approx(1000.0)


def test_wav_and_take_are_laid_out_on_the_timeline(server, tmp_path: Path) -> None:
    async def run():
        async with _pushing(server, 0.3, 0.5):
            captured = await record.capture(server, "test-head")
        return captured

    rec = asyncio.run(run())
    # A chunk the server never sent (a gap) is silence in the WAV, and the audio ends where the frames do.
    rec.audio = [rec.audio[0], (400.0, rec.audio[-1][1])]
    record.write_wav(tmp_path / "a.wav", rec)
    with wave.open(str(tmp_path / "a.wav")) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    assert pcm.size == 8000
    assert np.abs(pcm[1700:6300]).max() == 0 and np.abs(pcm[:1600]).max() > 1000 and np.abs(pcm[6400:]).max() > 1000
    record.write_take(tmp_path / "a.ndjson", rec)
    header, frames, end = read_take(tmp_path / "a.ndjson")
    assert header.face_id == "test-head" and len(frames) == 15 and end is not None and end.frames == 15


def _can_render() -> bool:
    try:
        import playwright  # noqa: F401, PLC0415
    except ImportError:
        return False
    try:
        record.find_ffmpeg()
    except record.RecordError:
        return False
    return True


@pytest.mark.skipif(not _can_render(), reason="needs playwright with a browser, and ffmpeg")
def test_record_renders_a_clip(server, tmp_path: Path) -> None:
    out = tmp_path / "clips" / "test.mp4"

    async def run():
        async with _pushing(server, 0.5, 0.2):
            try:
                rec = await record.record(server, "test-head", out, width=160, height=120, keep=True)
            except record.NoBrowserError as exc:
                pytest.skip(str(exc))
        return rec

    rec = asyncio.run(run())
    assert len(rec.frames) == 6
    assert out.exists() and out.stat().st_size > 0
    assert sorted(p.name for p in (tmp_path / "clips" / "test.frames").iterdir()) == [f"{i:06d}.png" for i in range(6)]
    assert (tmp_path / "clips" / "test.wav").exists() and (tmp_path / "clips" / "test.take.ndjson").exists()
    # ffmpeg itself (the skip already needs it) lists the streams: no ffprobe to be missing and skip this silently.
    listed = subprocess.run([record.find_ffmpeg(), "-hide_banner", "-i", str(out)], capture_output=True, text=True)
    streams = re.findall(r"Stream #\d+:\d+.*?: (Video|Audio):", listed.stderr)
    assert sorted(streams) == ["Audio", "Video"], listed.stderr


@pytest.mark.parametrize("name", ["clip.wav", "clip.WAV", "Clip.Wav"])
def test_a_clip_that_could_alias_its_own_wav_or_take_is_refused_before_waiting(tmp_path: Path, name: str) -> None:
    # clip.WAV is clip.wav on a case-insensitive file system, where the video would replace the audio.
    with pytest.raises(record.RecordError, match="overwrite its own WAV"):
        asyncio.run(record.record("http://127.0.0.1:9", "x", tmp_path / name))


def test_an_unknown_quality_is_refused_before_waiting(tmp_path: Path) -> None:
    # No server is listening: the refusal must come before record() reaches for one.
    with pytest.raises(record.RecordError, match="quality 'ultra'"):
        asyncio.run(record.record("http://127.0.0.1:9", "x", tmp_path / "c.mp4", quality="ultra"))


@pytest.mark.parametrize(("given", "sent"), [({}, "high"), ({"quality": "low"}, "low")])
def test_the_viewer_is_asked_for_the_look(server, tmp_path: Path, monkeypatch, given, sent) -> None:
    urls = []

    async def render(page_url, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003 - stands in for the browser
        urls.append(page_url)

    monkeypatch.setattr(record, "render_frames", render)
    monkeypatch.setattr(record, "mux", lambda *a, **k: None)

    async def run():
        async with _pushing(server, 0.5, 0.2):
            await record.record(server, "test-head", tmp_path / "c.mp4", width=160, height=120, **given)

    asyncio.run(run())
    assert f"quality={sent}" in urls[0] and "record=1" in urls[0]


def test_an_unknown_scene_is_refused_before_waiting(tmp_path: Path) -> None:
    with pytest.raises(record.RecordError, match="scene 'warp'"):
        asyncio.run(record.record("http://127.0.0.1:9", "x", tmp_path / "c.mp4", scene="warp"))


def test_record_knows_the_viewers_scenes() -> None:
    backdrop = (Path(record.__file__).parent / "viewer" / "backdrop.js").read_text()
    table = backdrop.split("export const SCENES = {", 1)[1].split("};", 1)[0]
    assert tuple(re.findall(r"^\s*([a-z][a-z0-9-]*):", table, re.M)) == record.SCENES
    scenes = Path(record.__file__).parent / "viewer" / "scenes"
    for name in record.SCENES:  # a procedural scene's module, or a plate's directory
        assert (scenes / f"{name}.js").is_file() or (scenes / name / "background.json").is_file()


@pytest.mark.parametrize("scene", ["ftl", "none"])
def test_the_viewer_is_asked_for_the_scene(server, tmp_path: Path, monkeypatch, scene: str) -> None:
    urls = []

    async def render(page_url, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003 - stands in for the browser
        urls.append(page_url)

    monkeypatch.setattr(record, "render_frames", render)
    monkeypatch.setattr(record, "mux", lambda *a, **k: None)

    async def run():
        async with _pushing(server, 0.5, 0.2):
            await record.record(server, "test-head", tmp_path / "c.mp4", width=160, height=120, scene=scene)

    asyncio.run(run())
    assert f"scene={scene}" in urls[0]


def test_the_video_check_refuses_when_the_server_cannot_check(monkeypatch) -> None:
    import io
    import urllib.error

    def fail(code: int, body: bytes = b""):  # noqa: ANN202 - stands in for urlopen
        def urlopen(url, timeout):  # noqa: ANN001, ANN202
            raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(body))

        return urlopen

    monkeypatch.setattr(record, "open_http", fail(500))
    assert "could not check" in record.video_refusal("http://127.0.0.1:9", "someone")
    # The server's own "no such face" is left for the capture to report.
    monkeypatch.setattr(record, "open_http", fail(404, b'{"detail": "no face \'someone\'"}'))
    assert record.video_refusal("http://127.0.0.1:9", "someone") is None
    # Any other 404 (a proxy, a wrong base path, a server without the route) is not an answer: it refuses.
    for body in (b"", b'{"detail": "Not Found"}', b"<html>404</html>", b'{"detail": "no face \'someone-else\'"}'):
        monkeypatch.setattr(record, "open_http", fail(404, body))
        assert "has no consent check" in record.video_refusal("http://127.0.0.1:9", "someone")


@pytest.mark.parametrize("base", ["file:///etc", "ftp://host", "host:8109"])
def test_the_server_checks_hand_urllib_only_an_http_url(monkeypatch, base: str) -> None:
    """urllib reads ``file://`` too: a base that is not the server's http(s) or ws(s) address is refused, unopened."""
    opened = []
    monkeypatch.setattr(record, "open_http", lambda url, timeout: opened.append(url))
    for check in (record.video_refusal, record.scene_refusal):
        with pytest.raises(record.RecordError, match="http://host:8109"):
            check(base, "someone")
    assert opened == []


def test_a_ws_base_is_checked_over_http(monkeypatch) -> None:
    import io

    opened = []

    def urlopen(url, timeout):  # noqa: ANN001, ANN202
        opened.append(url)
        return io.BytesIO(b'{"ok": true}')

    monkeypatch.setattr(record, "open_http", urlopen)
    assert record.video_refusal("WSS://host:8109/", "someone") is None
    assert opened == ["https://host:8109/face/someone/consent?use=video"]


class _BrokenReply:
    """A reply whose headers came but whose body does not: the server answered, then the connection went."""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def __enter__(self) -> _BrokenReply:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        raise self.exc


@pytest.mark.parametrize(
    "exc", [ConnectionResetError("reset"), http.client.IncompleteRead(b'{"ok": tr'), OSError("tls")]
)
def test_the_video_check_refuses_a_reply_that_breaks_off(monkeypatch, exc: BaseException) -> None:
    """Only a server that cannot be reached is left to the capture: one that started answering has been reached."""
    monkeypatch.setattr(record, "open_http", lambda url, timeout: _BrokenReply(exc))
    assert "broke off" in (record.video_refusal("http://127.0.0.1:9", "someone") or "")
    monkeypatch.setattr(record, "open_http", lambda url, timeout: _BrokenReply(TimeoutError()))
    assert "timed out" in (record.video_refusal("http://127.0.0.1:9", "someone") or "")


def test_a_built_in_scene_needs_no_server(monkeypatch) -> None:
    """A built-in scene is the viewer's own: neither a server that is down nor one whose list omits it refuses it."""
    import io

    for name in record.SCENES:
        assert record.scene_refusal("http://127.0.0.1:9", name) is None
    monkeypatch.setattr(record, "open_http", lambda url, timeout: io.BytesIO(b'[{"name": "rain"}]'))
    assert record.scene_refusal("http://127.0.0.1:9", record.SCENES[0]) is None


class _EndlessReply:
    """A reply that never ends: reading all of it would never return."""

    def __init__(self) -> None:
        self.read_sizes: list[int] = []

    def __enter__(self):  # noqa: ANN204
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        if size < 0:
            raise AssertionError("read the whole of an endless reply")
        return b"[" + b" " * (size - 1)


def test_the_plate_and_consent_checks_read_only_a_capped_reply(monkeypatch) -> None:
    reply = _EndlessReply()
    monkeypatch.setattr(record, "open_http", lambda url, timeout: reply)
    assert "could not list its plates" in (record.scene_refusal("http://127.0.0.1:9", "a-plate") or "")
    assert "not a verdict" in (record.video_refusal("http://127.0.0.1:9", "someone") or "")
    assert reply.read_sizes == [record.REPLY_CAP + 1] * 2


@pytest.mark.parametrize("reply", [b"null", b"[]", b'"ok"', b"{}", b'{"ok": "true"}', b'{"ok": 1}', b'{"error": "x"}'])
def test_the_video_check_refuses_a_reply_that_is_not_a_verdict(monkeypatch, reply: bytes) -> None:
    import io

    monkeypatch.setattr(record, "open_http", lambda url, timeout: io.BytesIO(reply))
    assert "gave no verdict" in record.video_refusal("http://127.0.0.1:9", "someone")


def test_the_video_check_allows_only_an_ok_verdict(monkeypatch) -> None:
    import io

    def answer(body: bytes):  # noqa: ANN202 - stands in for urlopen
        return lambda url, timeout: io.BytesIO(body)

    monkeypatch.setattr(record, "open_http", answer(b'{"ok": true}'))
    assert record.video_refusal("http://127.0.0.1:9", "someone") is None
    monkeypatch.setattr(record, "open_http", answer(b'{"ok": false, "reason": "expired", "detail": "gone"}'))
    assert record.video_refusal("http://127.0.0.1:9", "someone") == "someone may not be recorded: gone"


@pytest.mark.skipif(not _can_render(), reason="needs playwright with a browser, and ffmpeg")
@pytest.mark.parametrize("scene", ["", *record.SCENES])
def test_two_recordings_of_one_take_match_at_high(server, tmp_path: Path, scene: str) -> None:
    # high adds film grain, whose noise once followed the composer's wall clock: how long the browser took (#81).
    # A backdrop runs on the posed frame's time too, a plate's images loaded before the first pose.
    async def run():
        async with _pushing(server, 0.5, 0.2):
            rec = await record.capture(server, "test-head")
        page = f"{server}/?face=test-head&record=1&hud=0&display=flat&quality=high" + (
            f"&scene={scene}" if scene else ""
        )
        try:
            for n in ("a", "b"):
                await record.render_frames(page, rec, tmp_path / n, width=160, height=120)
        except record.NoBrowserError as exc:
            pytest.skip(str(exc))
        return rec

    rec = asyncio.run(run())
    names = [f"{f.seq:06d}.png" for f in rec.frames]
    assert len(names) == 6
    for name in names:
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes(), name


def test_the_viewer_is_asked_for_the_framing(server, tmp_path: Path, monkeypatch) -> None:
    urls = []

    async def render(page_url, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003 - stands in for the browser
        urls.append(page_url)

    monkeypatch.setattr(record, "render_frames", render)
    monkeypatch.setattr(record, "mux", lambda *a, **k: None)

    async def run():
        async with _pushing(server, 0.5, 0.2):
            await record.record(server, "test-head", tmp_path / "c.mp4", width=160, height=120, framing="waist")

    asyncio.run(run())
    assert "framing=waist" in urls[0]
    with pytest.raises(record.RecordError, match="framing 'feet'"):
        asyncio.run(record.record("http://127.0.0.1:9", "x", tmp_path / "c.mp4", framing="feet"))


REAL_HEAD = Path(__file__).resolve().parent.parent / "assets" / "stock-01"


def test_the_real_head_record_comment_matches_the_two_level_pixel_bound() -> None:
    """The comment used to say GPU noise was one level while the assertion allowed two."""
    src = inspect.getsource(test_a_real_head_records_the_same_twice)  # not the file: these lines would match themselves
    comment = " ".join(src.split("assets =", 1)[0].replace("#", " ").split())  # however its lines are wrapped
    assert "up to two levels apart between runs" in comment
    assert "diff.max() <= 2" in src
    assert "one level" not in comment


@pytest.mark.skipif(not _can_render(), reason="needs playwright with a browser, and ffmpeg")
@pytest.mark.skipif(not (REAL_HEAD / "manifest.json").is_file(), reason="needs a real head: make head (stock-01)")
@pytest.mark.parametrize("framing", ["head", "waist", "full"])
def test_a_real_head_records_the_same_twice(tmp_path: Path, framing: str) -> None:
    # The one-triangle fixture cannot show what a real head does: textures, alpha-tested and blended parts, a rig,
    # a body (#108). The GPU still blends a few pixels of the blended layers (hair fringe, lashes, brows) up to two
    # levels apart between runs; anything more is a bug (a stale frame was hundreds of pixels, by up to 90).
    assets = tmp_path / "assets"
    shutil.copytree(REAL_HEAD, assets / "stock-01")
    manifest = json.loads((assets / "stock-01" / "manifest.json").read_text())
    if framing != "head" and framing not in manifest.get("framings", {}):
        pytest.skip(f"stock-01 here has no {framing} framing: fetch it again (scripts/fetch_stock_head.py)")
    with live_server(create_app(Settings(assets_dir=assets))) as url:

        async def run():
            async with _pushing(url, 0.5, 1.2, face="stock-01"):
                rec = await record.capture(url, "stock-01")
            page = f"{url}/?face=stock-01&record=1&hud=0&display=flat&quality=high&framing={framing}"
            try:
                for n in ("a", "b"):
                    await record.render_frames(page, rec, tmp_path / n, width=640, height=480)
            except record.NoBrowserError as exc:
                pytest.skip(str(exc))
            return rec

        rec = asyncio.run(run())

    def pixels(path: Path) -> np.ndarray:
        raw = subprocess.run(
            [record.find_ffmpeg(), "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True,
            check=True,
        ).stdout
        return np.frombuffer(raw, np.uint8).reshape(480, 640, 3).astype(int)

    assert rec.frames, "nothing was recorded: there is nothing to compare"
    for frame in rec.frames:
        name = f"{frame.seq:06d}.png"
        diff = np.abs(pixels(tmp_path / "a" / name) - pixels(tmp_path / "b" / name)).max(axis=2)
        assert diff.max() <= 2 and (diff > 0).sum() <= 50, (
            f"{name}: {(diff > 0).sum()} pixels differ, by up to {diff.max()}"
        )


def _recording(frames: int = 3) -> record.Recording:
    from argus_mask.models import Frame, StreamHeader  # noqa: PLC0415

    header = StreamHeader(
        face_id="f", session_id="s", fps=30, seed=0, blendshapes=[], audio={"sample_rate": 8000}, driver={"name": "e"}
    )
    return record.Recording(header, [Frame(seq=i, t_ms=i * 33, weights=[]) for i in range(frames)])


def test_a_chunk_before_zero_keeps_its_tail_at_the_start() -> None:
    rec = _recording(0)  # 8 samples a millisecond
    rec.audio = [(-0.25, np.arange(1, 6, dtype=np.float32)), (0.375, np.full(2, 9, dtype=np.float32))]
    assert rec.pcm().tolist() == [3, 4, 5, 9, 9]
    rec.audio = [(-1.25, np.ones(3, dtype=np.float32)), (0.0, np.full(2, 7, dtype=np.float32))]
    assert rec.pcm().tolist() == [7, 7]  # wholly before 0: dropped, not written over the tail


def test_a_timed_out_video_check_refuses(monkeypatch) -> None:
    import urllib.error  # noqa: PLC0415

    def raising(exc: BaseException):  # noqa: ANN202 - stands in for urlopen
        def urlopen(url, timeout):  # noqa: ANN001, ANN202
            raise exc

        return urlopen

    for exc in (TimeoutError("timed out"), urllib.error.URLError(TimeoutError("timed out"))):
        monkeypatch.setattr(record, "open_http", raising(exc))
        assert "timed out" in record.video_refusal("http://127.0.0.1:9", "someone")
    monkeypatch.setattr(record, "open_http", raising(urllib.error.URLError(ConnectionRefusedError())))
    assert record.video_refusal("http://127.0.0.1:9", "someone") is None  # down: left for the capture
    monkeypatch.setattr(record, "open_http", raising(http.client.RemoteDisconnected("closed")))
    assert record.video_refusal("http://127.0.0.1:9", "someone") is None  # closed before any status line


def test_ffmpeg_reads_no_stdin_and_cannot_hang(monkeypatch, tmp_path: Path) -> None:
    calls = []

    def run(command, **kwargs):  # noqa: ANN001, ANN003, ANN202 - stands in for subprocess.run
        calls.append((command, kwargs))
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

    monkeypatch.setattr(record, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(record.subprocess, "run", run)
    with pytest.raises(record.RecordError, match="did not finish"):
        record.mux(tmp_path, tmp_path / "a.wav", tmp_path / "a.mp4", 30)
    command, kwargs = calls[0]
    assert "-nostdin" in command and kwargs["stdin"] is subprocess.DEVNULL and kwargs["timeout"]


@pytest.mark.parametrize("name", ["c.wav", "c.frames"])
def test_a_clip_named_like_its_sidecars_is_refused_before_waiting(tmp_path: Path, name: str) -> None:
    with pytest.raises(record.RecordError, match="overwrite its own"):
        asyncio.run(record.record("http://127.0.0.1:9", "x", tmp_path / name))


def test_the_frames_are_removed_off_the_event_loop(monkeypatch, tmp_path: Path) -> None:
    import threading  # noqa: PLC0415

    threads = []
    real = shutil.rmtree

    def rmtree(path, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        threads.append(threading.current_thread())
        return real(path, *args, **kwargs)

    async def capture(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        return _recording()

    async def render(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        pass

    monkeypatch.setattr(record, "video_refusal", lambda base, face: None)
    monkeypatch.setattr(record, "capture", capture)
    monkeypatch.setattr(record, "render_frames", render)
    monkeypatch.setattr(record, "mux", lambda *a, **k: None)
    monkeypatch.setattr(record.shutil, "rmtree", rmtree)
    asyncio.run(record.record("http://127.0.0.1:9", "x", tmp_path / "c.mp4"))
    assert len(threads) == 2 and threading.main_thread() not in threads


def test_a_backend_failing_with_no_message_closes_its_browser_and_falls_through(monkeypatch, tmp_path: Path) -> None:
    import sys  # noqa: PLC0415
    import types  # noqa: PLC0415

    closed = []

    class Browser:
        async def new_page(self, **kwargs):  # noqa: ANN003, ANN202
            raise TimeoutError

        async def close(self) -> None:
            closed.append(self)

    class Chromium:
        async def launch(self, args):  # noqa: ANN001, ANN202
            return Browser()

    class Playwright:
        chromium = Chromium()

        async def __aenter__(self):  # noqa: ANN204
            return self

        async def __aexit__(self, *exc) -> None:  # noqa: ANN002
            pass

    api = types.ModuleType("playwright.async_api")
    api.async_playwright = Playwright
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", api)
    with pytest.raises(record.RecordError, match="gpu: TimeoutError; software: TimeoutError") as failed:
        asyncio.run(record.render_frames("http://x/", _recording(), tmp_path / "frames"))
    assert len(closed) == len(record.BACKENDS)
    # A browser started, so this is a failure to render: the tests above must not skip on it.
    assert not isinstance(failed.value, record.NoBrowserError)

    async def not_installed(self, args):  # noqa: ANN001, ANN202
        raise RuntimeError("Executable doesn't exist")

    monkeypatch.setattr(Chromium, "launch", not_installed)
    with pytest.raises(record.NoBrowserError, match="Executable doesn't exist"):
        asyncio.run(record.render_frames("http://x/", _recording(), tmp_path / "none"))


def _raw_ssl_error(reason: str) -> ssl.SSLError:
    """An SSLError as the ssl module raises it, with its own short ``reason``: urllib passes one raised while the
    reply's status line is read through unwrapped."""
    exc = ssl.SSLError(8, f"EOF occurred in violation of protocol ({reason})")
    exc.reason = reason
    return exc


@pytest.mark.parametrize(
    "exc",
    [
        urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate expired")),
        ssl.SSLError(1, "handshake failure"),
        _raw_ssl_error("UNEXPECTED_EOF_WHILE_READING"),
    ],
)
def test_a_video_check_that_fails_tls_refuses(monkeypatch, exc: BaseException) -> None:
    """A server whose certificate cannot be verified answered: it was reached, so its check cannot be skipped."""

    def urlopen(url, timeout):  # noqa: ANN001, ANN202
        raise exc

    monkeypatch.setattr(record, "open_http", urlopen)
    assert "failed TLS" in (record.video_refusal("https://host:8109", "someone") or "")


@pytest.mark.parametrize("exc", [http.client.BadStatusLine("SSH-2.0"), http.client.LineTooLong("header")])
def test_a_video_check_answered_in_something_other_than_http_refuses(monkeypatch, exc: BaseException) -> None:
    def urlopen(url, timeout):  # noqa: ANN001, ANN202
        raise exc

    monkeypatch.setattr(record, "open_http", urlopen)
    assert "was not HTTP" in (record.video_refusal("http://127.0.0.1:9", "someone") or "")


@pytest.mark.parametrize("exc", [http.client.IncompleteRead(b'[{"name": "x'), http.client.BadStatusLine("x")])
def test_a_plate_list_that_breaks_off_refuses_the_scene(monkeypatch, exc: BaseException) -> None:
    """A broken plate listing refuses the scene with a reason, rather than escaping as a crash."""

    def urlopen(url, timeout):  # noqa: ANN001, ANN202
        if isinstance(exc, http.client.BadStatusLine):
            raise exc
        return _BrokenReply(exc)

    monkeypatch.setattr(record, "open_http", urlopen)
    assert "could not list its plates" in (record.scene_refusal("http://127.0.0.1:9", "a-plate") or "")


@pytest.mark.parametrize(
    ("listing", "why"),
    [
        (b'[{"name": 7}]', "could not list its plates: a plate name that is not text: [7]"),
        (b'[{"name": null}, {"name": "lake"}]', "could not list its plates: a plate name that is not text: [None]"),
        (b"[]", "the server serves no plates"),
    ],
    ids=["a-number", "a-null", "none-listed"],
)
def test_a_plate_list_with_names_that_are_not_text_refuses_with_a_reason(monkeypatch, listing: bytes, why: str) -> None:
    """A name that is not a string is a broken listing, said as one; an empty listing says there are none."""
    import contextlib
    import io

    monkeypatch.setattr(record, "open_http", lambda url, timeout: contextlib.nullcontext(io.BytesIO(listing)))
    assert why in (record.scene_refusal("http://127.0.0.1:9", "a-plate") or "")


@pytest.mark.parametrize(
    ("code", "body", "expect_none"),
    [
        (404, b'{"detail": "no face \'alice\'"}', True),
        (404, b'{"detail": "Not Found"}', False),
        (500, b"boom", False),
    ],
    ids=["404-no-such-face", "404-generic", "500"],
)
def test_video_refusal_closes_http_error_body_on_all_error_branches(
    monkeypatch, code: int, body: bytes, expect_none: bool
) -> None:
    import io  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415

    fp = io.BytesIO(body)
    held: list[urllib.error.HTTPError] = []

    def fail(url: str, timeout: float):  # noqa: ANN202
        exc = urllib.error.HTTPError(url, code, "err", None, fp)
        held.append(exc)  # keep a ref so CPython's exc-clearing does not mask a missing close()
        raise exc

    monkeypatch.setattr(record, "open_http", fail)
    result = record.video_refusal("http://127.0.0.1:9", "alice")
    assert (result is None) is expect_none
    assert fp.closed, f"HTTPError response body leaked on HTTP {code}"


def test_mux_leaves_existing_output_untouched_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed mux writes to a sibling temp file and cleans it up instead of overwriting out."""
    import subprocess

    out = tmp_path / "clip.mp4"
    out.write_bytes(b"good-previous-video")
    wav = tmp_path / "audio.wav"
    wav.write_bytes(b"")
    frames = tmp_path / "frames"
    frames.mkdir()

    def fake_run(command, **kwargs):  # noqa: ANN001, ANN003, ANN202
        Path(command[-1]).write_bytes(b"partial-junk")
        return subprocess.CompletedProcess(command, 1, "", "boom")

    monkeypatch.setattr(record, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(record.subprocess, "run", fake_run)
    with pytest.raises(record.RecordError, match="boom"):
        record.mux(frames, wav, out, 30)
    assert out.read_bytes() == b"good-previous-video"
    assert [p.name for p in tmp_path.iterdir() if p.suffix == ".mp4"] == ["clip.mp4"]
