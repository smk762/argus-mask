"""The Voices page's state: checked clips, the voices made from them, and generated candidates.

A clip is checked (`argus_mask.voice.analyse`) as it is uploaded, and staged under
``<voices>/.staged/<sha256>.wav``, so making a voice names clips by hash and nothing is sent
twice. Making a voice sends the chosen clips and their transcript to the TTS service's
``/clone-voice`` (Miso's contract) and writes ``<voices>/<id>/voice.json``: where the voice
came from, the clips by hash, the delivery, and the check's verdict. The clips are kept beside
it. Like a face, a voice carries its provenance: generated (no real person), the user's own,
a consenting speaker's under a release (by the release's hash, never the document), or personal:
anything else for the user's own use, which records where it came from and is never cleared to
show or share.

A generated candidate is a TTS service's own speaker (or a described voice, on a service that
designs them) reading a script: a voice no real person owns, with a transcript known exactly.
Generating one takes a minute or so on an RTX 3090, so it runs as a job the page polls.

The texts sent (scripts, test lines) go to the TTS service and are never logged.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import uuid
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import structlog
from argus_cortex.gpu import GpuLeaseRefused, GpuLeaseTimeout, NullCoordinator

from argus_mask import client
from argus_mask.audio import PcmDecoder
from argus_mask.consent import Outstanding, finish, outstanding, utc_today
from argus_mask.editor.jobs import JOBS_KEEP
from argus_mask.gpu import VOICE_MAKE, lease
from argus_mask.voice import analyse

log = structlog.get_logger(__name__)

VOICE_ID = r"^[a-z0-9][a-z0-9-]{0,62}$"
SOURCES = ("generated", "own", "consented", "personal")
# The sources that may be used beyond the user's own speakers. ``personal`` (a character, an actor, anything
# lawful to use privately) is not cleared to show or share.
CLEARED_SOURCES = frozenset({"generated", "own", "consented"})
DELIVERIES = ("neutral", "warm", "bright", "calm", "brisk", "serious", "playful", "other")
STAGED_KEEP = 60  # checked clips kept for the page to use; the oldest go first
RETRACT_EVERY_S = 15 * 60.0  # how often a revoked voice's clone is asked for again while its service will not delete it
PAD_S = 0.2  # quiet put either side of a generated candidate, as a recorded clip should have


def wav_bytes(samples: np.ndarray, rate: int) -> bytes:
    """Mono float samples as a 16-bit WAV file."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.clip(samples, -1.0, 32767 / 32768) * 32768).round().astype("<i2").tobytes())
    return buffer.getvalue()


def pcm_to_float(data: bytes, fmt) -> np.ndarray:  # noqa: ANN001 - an AudioFormat
    """Whole PCM in the service's format as mono float32, as the server decodes a source's audio."""
    return PcmDecoder(fmt).feed(data)


class VoiceError(ValueError):
    """A request the Voices page cannot carry out, with the reason."""


class VoiceStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.staged = self.root / ".staged"
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}  # one per voice id: a voice's clips and record change together

    # -- staged clips --

    def stage(self, data: bytes) -> str:
        """Keep an uploaded (or generated) WAV by its hash; returns the hash."""
        sha = hashlib.sha256(data).hexdigest()
        self.staged.mkdir(parents=True, exist_ok=True)
        path = self.staged / f"{sha}.wav"
        try:
            os.utime(path)  # already here: now the newest
        except FileNotFoundError:
            # a temp name of its own: two requests staging the same clip each write and replace their own
            tmp = path.with_name(f"{sha}.{uuid.uuid4().hex}.part")
            try:
                tmp.write_bytes(data)
                tmp.replace(path)
            except BaseException:
                tmp.unlink(missing_ok=True)  # never evicted: nothing lists a .part
                raise
        # Another request may evict (or be evicting) the same files: one gone between listing and stat is skipped.
        dated = []
        for p in self.staged.glob("*.wav"):
            try:
                dated.append((p.stat().st_mtime, p))
            except FileNotFoundError:
                continue
        for _, p in sorted(dated, reverse=True)[STAGED_KEEP:]:
            p.unlink(missing_ok=True)
        return sha

    def clip(self, sha: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise VoiceError("not a clip")
        path = self.staged / f"{sha}.wav"
        if not path.is_file():
            raise VoiceError("that clip is no longer here: check it again")
        return path

    # -- voices --

    def records(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        out = []
        for path in sorted(self.root.glob("*/voice.json")):
            try:
                out.append(json.loads(path.read_text()))
            except (OSError, ValueError):
                continue
        return sorted(out, key=lambda r: r.get("created", 0), reverse=True)

    def record(self, voice_id: str) -> dict | None:
        if not re.fullmatch(VOICE_ID, voice_id):
            return None
        path = self.root / voice_id / "voice.json"
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    def write(self, record: dict, clips: Sequence[Path | bytes]) -> None:
        """Keep a voice's record and its clips, each a WAV file to copy or the WAV's bytes."""
        voice_id = record.get("id")
        if not isinstance(voice_id, str) or not re.fullmatch(VOICE_ID, voice_id):
            raise VoiceError(f"{voice_id!r} is not a voice id")
        with self._guard:
            lock = self._locks.setdefault(voice_id, threading.Lock())
        with lock:
            self._write(self.root / voice_id, record, clips)

    @staticmethod
    def _write(folder: Path, record: dict, clips: Sequence[Path | bytes]) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        # Everything new is copied under temp names of its own first, so a copy that fails (a staged clip evicted
        # meanwhile, a full disk) leaves the voice as it was, and a clip re-saved from the folder itself is read
        # before anything replaces it.
        part = uuid.uuid4().hex
        made = [(folder / f"clip-{i + 1}.wav.{part}.part", folder / f"clip-{i + 1}.wav") for i in range(len(clips))]
        tmp = folder / f"voice.json.{part}.part"
        try:
            for (temp, _), clip in zip(made, clips, strict=True):
                if isinstance(clip, bytes):
                    temp.write_bytes(clip)
                else:
                    shutil.copyfile(clip, temp)
            tmp.write_text(json.dumps(record, indent=2) + "\n")
        except BaseException:
            for temp, _ in made:
                temp.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
            raise
        for temp, final in made:
            temp.replace(final)
        # The folder holds this record's clips and no others: one left from an earlier voice would be cloned from.
        keep = {final.name for _, final in made}
        for old in folder.glob("clip-*.wav"):
            if old.name not in keep:
                old.unlink()
        tmp.replace(folder / "voice.json")

    def trash(self, voice_id: str) -> bool:
        if not re.fullmatch(VOICE_ID, voice_id):
            return False
        # The same lock write() holds: a delete and a save of this voice happen one at a time.
        with self._guard:
            lock = self._locks.setdefault(voice_id, threading.Lock())
        with lock:
            folder = self.root / voice_id
            if not (folder / "voice.json").is_file():
                return False
            bin_ = self.root / ".trash"
            bin_.mkdir(parents=True, exist_ok=True)
            # unique: the same id made and deleted again within a second must not land on the first one's folder
            folder.replace(bin_ / f"{voice_id}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}")
            return True


def provenance(source: dict) -> dict:
    """The source of a voice, checked: generated (by what), the user's own, a consenting speaker's (under what), or
    personal (from where)."""
    kind = str(source.get("kind") or "")
    if kind not in SOURCES:
        raise VoiceError(f"say where the voice comes from: one of {', '.join(SOURCES)}")
    out: dict = {"kind": kind}
    if kind == "generated":
        out["generator"] = str(source.get("generator") or "").strip()[:300]
        if not out["generator"]:
            raise VoiceError("a generated voice names what made it (the TTS model and speaker, or the description)")
    elif kind == "consented":
        release = str(source.get("release_sha256") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", release):
            raise VoiceError("a consenting speaker's voice needs the sha256 of the signed release (never the release)")
        out["release_sha256"] = release
        out["speaker"] = str(source.get("speaker") or "").strip()[:120]
        if not out["speaker"]:
            raise VoiceError("name the consenting speaker, as the release does")
    elif kind == "personal":
        out["origin"] = str(source.get("origin") or "").strip()[:300]
        if not out["origin"]:
            raise VoiceError("say where the clips come from, for your own record")
    if kind != "personal":  # personal records where the clips come from instead
        if not source.get("confirmed"):
            raise VoiceError("confirm the recording is not of anyone who has not agreed to it")
        out["confirmed"] = True
    out["cleared"] = kind in CLEARED_SOURCES
    return out


@dataclass
class Generation:
    id: str
    state: str = "running"  # running, done, failed
    error: str | None = None
    result: dict | None = None
    started: float = field(default_factory=time.monotonic)
    ended: float | None = None
    task: asyncio.Task | None = None

    def public(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "error": self.error,
            "result": self.result,
            "seconds": round((self.ended or time.monotonic()) - self.started, 1),
        }


class Generations:
    """Synthetic candidates: a TTS service reading a script in a voice no one owns."""

    def __init__(self, store: VoiceStore, gpu: Any = None) -> None:  # noqa: ANN401 - a cortex GpuCoordinator
        self.store = store
        self.gpu = gpu if gpu is not None else NullCoordinator()  # the TTS service's GPU: a VOICE_MAKE lease
        self.jobs: dict[str, Generation] = {}

    def start(self, tts_url: str, body: dict) -> Generation:
        if any(j.state == "running" for j in self.jobs.values()):
            raise VoiceError("a candidate is already being generated: one at a time, the GPU is shared")
        job = Generation(id=uuid.uuid4().hex[:12])
        self.jobs[job.id] = job
        for old in [j for j in self.jobs.values() if j.state != "running"][:-JOBS_KEEP]:
            self.jobs.pop(old.id, None)

        async def run() -> None:
            try:
                async with lease(self.gpu, VOICE_MAKE, f"argus-mask:voice-candidate:{job.id}"):
                    # cancelled while the reply is still opening, the reply is closed when it arrives, not leaked
                    reply = await client._open_tts_cancellable(tts_url, body)
                    # Capped, and cut on a stop: a service that never stops must neither fill memory nor hold the
                    # app.
                    limit = int(client.MAX_BUFFERED_S * reply.fmt.sample_rate) * client._frame_bytes(reply.fmt)
                    try:
                        data = await client._cancellable(
                            asyncio.to_thread(client._read_capped, reply, limit), cut=reply.cut
                        )
                    finally:
                        reply.close()
                samples = pcm_to_float(data, reply.fmt)
                if not len(samples):
                    raise client.ClientError("the TTS service sent no audio")
                rate = reply.fmt.sample_rate
                pad = np.zeros(int(PAD_S * rate), np.float32)
                padded = np.concatenate([pad, samples, pad])
                # off the event loop: the editor keeps answering while the clip is written and measured
                sha = await asyncio.to_thread(self.store.stage, wav_bytes(padded, rate))
                report = await asyncio.to_thread(analyse, padded, rate, body["text"], generated=True)
                job.result = {"sha": sha, "transcript": body["text"], "report": report.public()}
                job.state = "done"
            except (client.ClientError, GpuLeaseRefused, GpuLeaseTimeout) as exc:
                job.state, job.error = "failed", str(exc)
            except Exception as exc:  # noqa: BLE001 - the page must hear of it
                job.state, job.error = "failed", f"{type(exc).__name__}: {exc}"
                log.warning("voice_generate_failed", reason=str(exc))
            finally:
                job.ended = time.monotonic()

        def settled(task: asyncio.Task) -> None:
            # A cancelled run (stop_all, or cancelled before it began) catches nothing: it must not stay "running",
            # which would refuse every later start and never be pruned.
            if job.state == "running":
                job.state, job.error = "failed", "cancelled" if task.cancelled() else "stopped"
                job.ended = job.ended or time.monotonic()

        job.task = asyncio.create_task(run())
        job.task.add_done_callback(settled)
        return job

    async def stop_all(self) -> None:
        tasks = [j.task for j in self.jobs.values() if j.task is not None and not j.task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class Retractions:
    """Revoked voices whose clone is still on its TTS service: shown until the service confirms the delete, and tried
    again at startup and every :data:`RETRACT_EVERY_S` (#243).

    What is left to do is read from disk each time (:func:`argus_mask.consent.outstanding`), so a ``consent revoke``
    run beside the editor, a restart, and a revocation dated in the future that has come into effect are all picked
    up. Only why the last try failed is kept here. Nothing is deleted on a read-only editor; the voices still show.
    """

    def __init__(self, assets_dir: Path, voices_dir: Path, clock: Callable[[], datetime], *, read_only: bool) -> None:
        self.assets_dir = Path(assets_dir)
        self.voices_dir = Path(voices_dir)
        self.clock = clock
        self.read_only = read_only
        self._failed: dict[str, str] = {}  # voice id -> why its last try failed
        self._task: asyncio.Task | None = None

    def left(self) -> list[Outstanding]:
        return outstanding(self.assets_dir, self.voices_dir, today=utc_today(self.clock()))

    def listing(self) -> list[dict]:
        """For the Voices page: each voice still to delete, where, and why the last try did not."""
        return [{"id": v.voice_id, "tts": v.tts, "reason": self._failed.get(v.voice_id)} for v in self.left()]

    async def retry(self) -> None:
        """Try each outstanding deletion once, one at a time. Whatever stops one is kept and logged, never raised."""
        if self.read_only:
            return
        left = await asyncio.to_thread(self.left)
        self._failed = {k: why for k, why in self._failed.items() if k in {v.voice_id for v in left}}
        for voice in left:
            try:
                why = await asyncio.to_thread(
                    finish,
                    self.voices_dir,
                    voice,
                    stamp=time.strftime("%Y%m%d-%H%M%S"),
                    delete_clone=client.delete_voice,
                )
            except Exception as exc:  # noqa: BLE001 - one voice's trouble must not end the retries
                why = f"{type(exc).__name__}: {exc}"
            if why is None:
                self._failed.pop(voice.voice_id, None)
                log.info("revoked_voice_deleted", voice=voice.voice_id, tts=voice.tts)
            else:
                if self._failed.get(voice.voice_id) != why:  # once per reason, not every quarter of an hour
                    log.warning("revoked_voice_still_on_service", voice=voice.voice_id, tts=voice.tts, reason=why)
                self._failed[voice.voice_id] = why

    def start(self) -> None:
        async def run() -> None:
            while True:
                try:
                    await self.retry()
                except Exception as exc:  # noqa: BLE001 - an unreadable folder now may be readable next time
                    log.warning("revoked_voices_not_read", reason=f"{type(exc).__name__}: {exc}")
                await asyncio.sleep(RETRACT_EVERY_S)

        self._task = asyncio.create_task(run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
