"""Record a session as a video clip, offline and frame-exact.

Screen capture of the viewer competes with the viewer for the machine and gets the
audio wherever the operating system puts it. A take is deterministic, so a clip
need not be captured at all: ``record`` listens on a face's viewer socket, keeps
the next session's header, frames and audio, then renders every frame in a
headless browser, one screenshot per frame, and muxes them with the audio. The
result is exactly what the stream said, whatever the recording machine was doing.

Needs the ``record`` extra (playwright and imageio-ffmpeg), and a browser for
playwright: ``playwright install chromium-headless-shell`` once.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import shutil
import ssl
import struct
import subprocess
import urllib.error
import urllib.request
import uuid
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

import numpy as np

from argus_mask.backgrounds import BUILT_IN_SCENES, NO_SCENE
from argus_mask.client import ClientError, server_http_url, view_url
from argus_mask.models import FRAMINGS, Frame, StreamEnd, StreamHeader
from argus_mask.take import render_take
from argus_mask.web import open_http

DEFAULT_WIDTH, DEFAULT_HEIGHT = 1280, 720
MUX_TIMEOUT_S = 3600  # an hour: far over any clip's encode, short of a stalled ffmpeg holding the caller forever
QUALITIES = ("low", "medium", "high")  # the viewer's look profiles (look.js)
SCENES = tuple(BUILT_IN_SCENES)  # the viewer's built-in backdrops (backdrop.js: SCENES); a test holds the two together
# Chromium's rendering backends, tried in order: the host's GPU over EGL, then SwiftShader in software.
BACKENDS = (
    ("gpu", ["--use-angle=gl-egl", "--ignore-gpu-blocklist", "--enable-gpu-rasterization"]),
    ("software", ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]),
)
WEBGL_RENDERER = """(() => {
  const gl = document.createElement('canvas').getContext('webgl2');
  const info = gl && gl.getExtension('WEBGL_debug_renderer_info');
  return info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : 'unknown renderer';
})()"""


class RecordError(Exception):
    """A clip that cannot be made."""


class NoBrowserError(RecordError):
    """No browser started on this machine, so no face was tried."""


@dataclass
class Recording:
    header: StreamHeader
    frames: list[Frame] = field(default_factory=list)
    end: StreamEnd | None = None
    audio: list[tuple[float, np.ndarray]] = field(default_factory=list)  # (start_ms, mono f32)

    @property
    def duration_ms(self) -> float:
        rate = self.header.audio.sample_rate
        sound = max((start + x.size * 1000.0 / rate for start, x in self.audio), default=0.0)
        return max(sound, (len(self.frames) * 1000.0 / self.header.fps) if self.frames else 0.0)

    def pcm(self) -> np.ndarray:
        """The audio laid out on the timeline from 0, as mono float32."""
        rate = self.header.audio.sample_rate
        out = np.zeros(int(round(self.duration_ms * rate / 1000)), dtype=np.float32)
        for start, x in self.audio:
            at = int(round(start * rate / 1000))
            skip, at = max(0, -at), max(0, at)  # a chunk starting before 0 loses its head, not its place
            n = max(0, min(x.size - skip, out.size - at))
            out[at : at + n] = x[skip : skip + n]
        return out


async def capture(base: str, face_id: str, *, on_wait: Callable[[], None] | None = None) -> Recording:
    """Wait on *face_id*'s viewer socket for the next whole session and keep it.

    A session already under way when the socket opens is skipped: its first audio is gone.
    """
    try:
        import websockets  # noqa: PLC0415
    except ImportError as exc:
        raise RecordError("record needs websockets: install argus-mask[cli]") from exc
    recording: Recording | None = None
    try:
        async with websockets.connect(view_url(base, face_id), max_size=2**22, proxy=None) as ws:
            # Only now: a session that starts before the socket is open is skipped, so whoever starts one
            # on this signal (the editor's Broadcast page does) must not be told any earlier.
            if on_wait:
                on_wait()
            async for raw in ws:
                if isinstance(raw, bytes):
                    if recording is not None:
                        (start_ms,) = struct.unpack_from("<d", raw, 0)
                        recording.audio.append((start_ms, np.frombuffer(raw[8:], dtype="<f4")))
                    continue
                message = json.loads(raw)
                kind = message.get("type")
                if kind == "header":
                    recording = Recording(StreamHeader.model_validate(message))
                elif kind == "frame" and recording is not None:
                    frame = Frame.model_validate(message)
                    if frame.seq != len(recording.frames):
                        recording = None  # joined mid-stream (or lost a frame): wait for the next session
                        continue
                    recording.frames.append(frame)
                elif kind == "end" and recording is not None:
                    if message.get("error"):
                        raise RecordError(f"the session failed: {message['error']}")
                    recording.end = StreamEnd.model_validate(message)
                    return recording
                elif kind == "error":
                    raise RecordError(str(message.get("detail")))
    except ClientError as exc:
        raise RecordError(str(exc)) from exc
    except websockets.ConnectionClosed as exc:
        raise RecordError(f"the server closed the viewer socket: {exc.reason or exc.code}") from exc
    except (OSError, websockets.InvalidURI, websockets.InvalidHandshake) as exc:
        raise RecordError(f"cannot reach {base}: {exc}") from exc
    raise RecordError("the server closed the viewer socket before a session ended")


def write_wav(path: Path, recording: Recording) -> None:
    pcm = np.clip(recording.pcm(), -1.0, 1.0)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(recording.header.audio.sample_rate)
        out.writeframes((pcm * 32767).astype("<i2").tobytes())


def write_take(path: Path, recording: Recording) -> None:
    end = recording.end or StreamEnd(frames=len(recording.frames), duration_ms=round(recording.duration_ms))
    path.write_text(render_take(recording.header, recording.frames, end), encoding="utf-8")


async def render_frames(
    page_url: str,
    recording: Recording,
    frames_dir: Path,
    *,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    on_progress: Callable[[int, int], None] | None = None,
    on_renderer: Callable[[str], None] | None = None,
) -> None:
    """One PNG per frame, named by sequence number, from the viewer in record mode."""
    try:
        from playwright.async_api import async_playwright  # noqa: PLC0415
    except ImportError as exc:
        raise RecordError(
            "record needs playwright: install argus-mask[record] and run `playwright install chromium-headless-shell`"
        ) from exc
    frames_dir.mkdir(parents=True, exist_ok=True)
    names = list(recording.header.blendshapes)
    async with async_playwright() as p:
        browser = page = None
        launched = False
        failures = []
        # The machine's GPU through EGL is about ten times faster than SwiftShader on a head this size.
        # A host with no usable GPU fails to load the face on the first try and falls through.
        for backend, args in BACKENDS:
            try:
                browser = await p.chromium.launch(args=args)
                launched = True
                page = await browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
                await page.goto(page_url)
                await page.wait_for_function(
                    "window.__mask && (window.__mask.ready || window.__mask.error)", timeout=60_000
                )
                error = await page.evaluate("window.__mask.error")
                if error:
                    raise RecordError(f"the viewer could not load the face: {error}")
                renderer = await page.evaluate(WEBGL_RENDERER)
                look = await page.evaluate("window.__mask.look && window.__mask.look.quality")
                if on_renderer:
                    on_renderer(f"{backend}: {renderer}" + (f", look {look}" if look else ""))
                break
            except Exception as exc:  # playwright's own error types vary by version
                try:
                    if browser is not None:
                        await browser.close()
                finally:
                    browser = page = None
                    failures.append(f"{backend}: {(str(exc).splitlines() or [type(exc).__name__])[0]}")
        if page is None or browser is None:
            why = "no browser could render the face: " + "; ".join(failures)
            raise RecordError(why) if launched else NoBrowserError(why)
        try:
            total = len(recording.frames)
            # The cues, before any pose: a body framing gestures by them (the viewer ignores them otherwise).
            cues = [[f.t_ms, f.cue.model_dump()] for f in recording.frames if f.cue]
            last = recording.frames[-1].t_ms if recording.frames else 0
            await page.evaluate("([c, last]) => window.__mask.cues && window.__mask.cues(c, last)", [cues, last])
            for i, frame in enumerate(recording.frames):
                await page.evaluate(
                    "([w, h, n, t]) => window.__mask.pose(w, h, n, t)",
                    [list(frame.weights), frame.head.model_dump(), names if i == 0 else None, frame.t_ms],
                )
                await page.screenshot(path=str(frames_dir / f"{frame.seq:06d}.png"), type="png")
                if on_progress:
                    on_progress(i + 1, total)
        finally:
            await browser.close()


def find_ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # noqa: PLC0415

        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError as exc:
        raise RecordError("record needs ffmpeg on PATH, or the record extra's imageio-ffmpeg") from exc


def mux(frames_dir: Path, wav: Path, out: Path, fps: int) -> None:
    """Frames and audio into one H.264/AAC MP4 (or VP9/Opus WebM, by the output's suffix)."""
    webm = out.suffix.lower() == ".webm"
    tmp = out.with_name(f".{out.stem}.{uuid.uuid4().hex}{out.suffix}")
    command = [
        find_ffmpeg(),
        "-nostdin",
        "-y",
        "-loglevel",
        "error",
        "-framerate",
        str(fps),
        "-i",
        str(frames_dir / "%06d.png"),
        "-i",
        str(wav),
        *(
            ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "30"]
            if webm
            else ["-c:v", "libx264", "-crf", "18", "-preset", "medium"]
        ),
        "-pix_fmt",
        "yuv420p",
        *(["-c:a", "libopus", "-b:a", "128k"] if webm else ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]),
        "-shortest",
        str(tmp),
    ]
    try:
        try:
            result = subprocess.run(
                command, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=MUX_TIMEOUT_S
            )
        except subprocess.TimeoutExpired as exc:
            raise RecordError(f"ffmpeg did not finish in {MUX_TIMEOUT_S} s") from exc
        if result.returncode != 0:
            raise RecordError(f"ffmpeg failed: {result.stderr.strip() or result.returncode}")
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


def _http(base: str) -> str:
    """The server's http(s) base, so urllib is only ever handed http(s): a ``file://`` or other base is refused."""
    try:
        url = server_http_url(base)
    except ClientError as exc:
        raise RecordError(f"{exc}: give the server's own address, e.g. http://host:8109") from exc
    if urlsplit(url).scheme not in ("http", "https"):  # urllib also opens file:, ftp: and data:
        raise RecordError(f"{base!r} is not the server's http(s) address: give one like http://host:8109")
    return url


REPLY_CAP = 1 << 20
"""The most a plate list or consent verdict may be: both are small, so a bigger reply is not one of them."""


class ReplyTooLong(ValueError):
    """A reply over :data:`REPLY_CAP`: read no further, and parse none of it."""


def _read_json(reply) -> object:  # noqa: ANN001 - urlopen's reply, or a stand-in
    """The JSON in *reply*, read only up to :data:`REPLY_CAP`, so a wrong address cannot fill memory."""
    body = reply.read(REPLY_CAP + 1)
    if len(body) > REPLY_CAP:
        raise ReplyTooLong(f"the reply is over {REPLY_CAP} bytes")
    return json.loads(body)


def scene_refusal(base: str, scene: str) -> str | None:
    """Why *scene* cannot be shown, if it cannot: not built in, and not a plate the server serves."""
    if scene in SCENES:
        return None  # the viewer draws it itself: the server's plate list has no say
    url = f"{_http(base)}/scenes"
    try:
        with open_http(url, timeout=5) as reply:
            names = [s["name"] for s in _read_json(reply)]
        if not all(isinstance(name, str) for name in names):
            raise ValueError(f"a plate name that is not text: {[n for n in names if not isinstance(n, str)]!r}")
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        return f"scene {scene!r}: not built in ({', '.join(SCENES)}), and the server could not list its plates: {exc}"
    if scene in names:
        return None
    if not names:
        return (
            f"scene {scene!r}: not built in ({', '.join(SCENES)}), and the server serves no plates "
            "(a plate the server refuses is not listed: plate check)"
        )
    return f"scene {scene!r}: choose from {', '.join(names)} (a plate the server refuses is not listed: plate check)"


def _no_such_face(exc: urllib.error.HTTPError, face_id: str) -> bool:
    """Whether a 404 is the server's own "no such face" (``face_or_404``'s detail), not a route that is not there."""
    try:
        body = json.loads(exc.read(4096))
    except (OSError, ValueError):
        return False
    return isinstance(body, dict) and body.get("detail") == f"no face {face_id!r}"


def video_refusal(base: str, face_id: str) -> str | None:
    """Why *face_id* may not be recorded to video, if the server says so: a real person's face whose release does
    not cover video. A face the server does not serve, or a server that cannot be reached, is left for the capture
    to report; any other failure to answer refuses, a timeout included (a slow server is not a down one), since the
    check cannot be skipped. Only a failure before the server answers is "cannot be reached": once its reply has
    begun, a connection that drops or a body cut short refuses, and so does a TLS failure or a reply that is not
    HTTP, since something did answer."""
    url = f"{_http(base)}/face/{quote(face_id, safe='')}/consent?use=video"
    try:
        reply = open_http(url, timeout=5)
    except urllib.error.HTTPError as exc:
        try:
            if exc.code == 404 and _no_such_face(exc, face_id):
                return None  # no such face: capture says so in its own words
            if exc.code == 404:  # a proxy, a wrong path, or a server without the check: not an answer about the face
                return (
                    f"{face_id} may not be recorded: {url} has no consent check (HTTP 404): give the address of an "
                    "argus-mask server new enough to check consent"
                )
            return f"{face_id} may not be recorded: the server could not check its consent (HTTP {exc.code})"
        finally:
            exc.close()
    except http.client.RemoteDisconnected:
        return None  # closed before any status line: unreachable, as a reset on the same path is
    except http.client.HTTPException as exc:  # something answered, but not in HTTP: not "unreachable"
        return f"{face_id} may not be recorded: the server's consent answer was not HTTP ({exc!r}): check the address"
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError):
            return f"{face_id} may not be recorded: the server's consent check timed out"
        tls = exc if isinstance(exc, ssl.SSLError) else reason  # a raw SSLError's own .reason is a short string
        if isinstance(tls, ssl.SSLError):  # a server answered but could not be trusted: not "unreachable"
            return (
                f"{face_id} may not be recorded: the server's consent check failed TLS ({tls}): "
                "fix its certificate or give its plain http address"
            )
        return None  # unreachable: capture says so in its own words
    try:
        with reply:
            verdict = _read_json(reply)
    except TimeoutError:
        return f"{face_id} may not be recorded: the server's consent check timed out"
    except (OSError, http.client.HTTPException) as exc:  # the server answered, then broke off: not "unreachable"
        return f"{face_id} may not be recorded: the server's consent answer broke off ({exc!r}): try again"
    except ReplyTooLong as exc:
        return f"{face_id} may not be recorded: the server's consent answer is not a verdict ({exc})"
    except ValueError:
        return f"{face_id} may not be recorded: the server's consent check did not answer in JSON"
    if not isinstance(verdict, dict) or not isinstance(verdict.get("ok"), bool):
        return f"{face_id} may not be recorded: the server's consent check gave no verdict"
    if verdict["ok"] is not True:
        return f"{face_id} may not be recorded: {verdict.get('detail') or 'its consent record does not cover video'}"
    return None


async def record(
    base: str,
    face_id: str,
    out: Path,
    *,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    display: str = "flat",
    bg: str = "",
    scene: str = "",
    framing: str = "head",
    quality: str = "high",
    keep: bool = False,
    on_wait: Callable[[], None] | None = None,
    on_captured: Callable[[Recording], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_renderer: Callable[[str], None] | None = None,
) -> Recording:
    """Capture the next session on *face_id* and write *out*, with the take and WAV beside it."""
    if width % 2 or height % 2:
        raise RecordError(f"{width}x{height}: the clip's width and height must be even (4:2:0 video)")
    if framing not in FRAMINGS:
        raise RecordError(f"framing {framing!r}: choose from {', '.join(FRAMINGS)}")
    if quality not in QUALITIES:  # before the wait: a typo should not cost the session
        raise RecordError(f"quality {quality!r}: choose from {', '.join(QUALITIES)}")
    out = Path(out)
    stem = out.with_suffix("")
    wav, take, frames_dir = Path(f"{stem}.wav"), Path(f"{stem}.take.ndjson"), Path(f"{stem}.frames")
    # Compared case-folded: on a case-insensitive file system (macOS, Windows) clip.WAV is clip.wav.
    if str(out.resolve()).casefold() in {str(p.resolve()).casefold() for p in (wav, take, frames_dir)}:
        raise RecordError(f"{out.name}: the clip would overwrite its own WAV, take or frames; name it .mp4 or .webm")
    # No scene: the face's own default, as on a screen; `none`: a plain background whatever the default.
    if scene and scene not in (*SCENES, NO_SCENE) and (why := await asyncio.to_thread(scene_refusal, base, scene)):
        raise RecordError(why)
    if (why := await asyncio.to_thread(video_refusal, base, face_id)) is not None:
        raise RecordError(why)
    recording = await capture(base, face_id, on_wait=on_wait)
    if not recording.frames:
        raise RecordError("the session had no frames")
    if on_captured:
        on_captured(recording)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Off the event loop: the editor records inside its own server, and must keep answering meanwhile.
    await asyncio.to_thread(write_wav, wav, recording)
    await asyncio.to_thread(write_take, take, recording)
    # Frames kept from an earlier, longer clip would join this one.
    await asyncio.to_thread(shutil.rmtree, frames_dir, ignore_errors=True)
    # The viewer's look profile (look.js). Offline, there is time for all of it: high by default.
    params = {"face": face_id, "record": "1", "hud": "0", "display": display, "quality": quality}
    params |= {"bg": bg} if bg else {}
    params |= {"scene": scene} if scene else {}
    params |= {"framing": framing} if framing != "head" else {}
    # A real person's voice is labelled in the clip as on a screen (the face's own label comes with its manifest).
    params |= {"disclosure": recording.header.disclosure} if recording.header.disclosure else {}
    try:
        await render_frames(
            f"{base.rstrip('/')}/?{urlencode(params)}",
            recording,
            frames_dir,
            width=width,
            height=height,
            on_progress=on_progress,
            on_renderer=on_renderer,
        )
        await asyncio.to_thread(mux, frames_dir, wav, out, recording.header.fps)
    finally:  # a failed or stopped render must not leave a directory of PNGs behind either
        if not keep:
            await asyncio.to_thread(shutil.rmtree, frames_dir, ignore_errors=True)
    return recording
