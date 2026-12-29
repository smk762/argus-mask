"""The face editor's HTTP app.

``GET  /health``                        whether a build can run, and why not; whether one is running
``GET  /library``                       the installed, licensed assets, by part (and ``clothes``, with a ``slot``)
``GET  /library/{part}/{name}/thumb``   an asset's thumbnail (PNG)
``GET  /modifiers``                     the shape sliders a preset may set (MakeHuman targets), by group
``GET  /presets``                       the faces the editor made: each preset, and whether it is previewed, exported
``POST /build``                         build a preset into a preview; answers when it is done (about 10 s)
``POST /export/{id}``                   copy a preview into the assets root, where the server serves it
``GET  /face/{id}``, ``/face/{id}/model``  a face, for the page: ``?from=preview`` or ``export``; by default
                                        the editor's preview, else its export
``GET  /cache/{key}``, ``/cache/{key}/model``  an earlier build, by the key /build answered with
``GET  /thumb/{id}``                    the stored picture of a face (``?from=preview|export``), 404 until one is made
``PUT  /thumb/{id}``                    store the picture a page rendered (``?model=<sha256 it showed>``, a JPEG)
``PUT  /favourites/{id}``               ``{"on": true}``: star an exported face, or take the star off
``GET  /saved``                         every face in the assets root and every preview, newest first
``GET  /saved/{id}/preset``             the preset behind a face the editor made (``?from=preview|export``)
``POST /saved/{id}/rename``             ``{"id": new id, "name": new name}``: the export and the preview together
``DELETE /saved/{id}``                  move a face the editor made to ``.trash/`` (``?from=preview|export``, default both;
                                        ``?any=1``: also one the editor did not make)
``GET  /faces.html``                    the saved-faces page
``GET  /guided.html``                   the guided head builder page (#174)
``GET  /guided``, ``/guided/{id}``      the guided builds, and one's record: every step's result, each with its status
                                        and what stands in the way of the next (``editor/guided.py``)
``POST /guided``                        create an empty guided build (``{"id", "name?"}``)
``POST /guided/{id}/pick``              choose a candidate (step 5; ``{"candidate"}``)
``POST /guided/{id}/scene``             background and shot (step 6; ``{"scene", "shot"}``; bright-floor advisory)
``POST /guided/{id}/save``              write the face the server serves (step 7; lookalike optional)
``POST /guided/{id}/overrule``          overrule an advisory on a face step (``{"step", "check", "reason"}``)
``POST /guided/{id}/candidates/{c}/overrule``  overrule an advisory on a candidate step
``GET  /guided/{id}/file/{path}``       a file a step kept (portrait, render, …)
``GET  /guided/{id}/candidates/{c}/head.zip``  the built head, for the page's preview
``GET  /guided/darkroom/records``       passed darkroom records to pick as a source (#167)
``POST /guided/{id}/source/generate``   generate a batch of source portraits through darkroom (a job; #167)
``POST /guided/{id}/candidates/{c}/source/pick``  take a darkroom record as the candidate's portrait
``POST /guided/{id}/candidates/{c}/source/upload``  upload a portrait with its provenance
``POST /guided/{id}/candidates/{c}/source/restyle``  image-to-image restyle through darkroom (a job)
``POST /guided/{id}/portrait``          run portrait checks on every source candidate (a job; #168)
``GET  /guided/{id}/portrait``          the batch ranked by how the checks went
``POST /guided/{id}/candidates/{candidate}/turns``  measure turn limits / hairline gaps (#170; a job)
``POST /guided/{id}/candidates/{candidate}/speech``  mouth in speech vs a reference head (#171; a job)
``POST /guided/{id}/candidates/{candidate}/age``  apparent age of the head against its portrait (#172; a job)
``POST /guided/{id}/candidates/{candidate}/build``  build a candidate's LAM head from its portrait (a job, queued:
                                        one head at a time); ``{"fit_shape": true}`` also fits its FLAME shape
``POST /guided/{id}/candidates/{candidate}/likeness``  score the head against its portrait (#169; a job)
``POST /guided/{id}/candidates/{candidate}/rest``  fit the head's rest set to its portrait (#169; a job)
``GET  /guided/{id}/jobs/{job}``, ``POST /guided/{id}/jobs/{job}/stop``  a guided job's progress; stop it
``GET  /broadcast/state``               the server's faces, who watches them, the TTS defaults, running broadcasts
``GET  /voices``                        the voices a (Wyoming) TTS service lists: ``?tts=`` its URL
``GET  /voices/all``                    the voices of every configured TTS service, by service
``POST /broadcast/say``, ``/broadcast/push``  say text through TTS, or play a WAV (the body), into a face
``GET  /broadcast/{job}``, ``POST /broadcast/{job}/stop``  a broadcast's progress; stop it
``GET  /broadcast.html``                the Broadcast page
``GET  /packs``                         the community asset packs in the catalogue, and which are installed
``POST /packs/{id}/install``            install a catalogued pack into MPFB's data (a job); ``GET /packs/jobs/{job}``
``GET  /packs.html``                    the Asset packs page
``GET  /``                              the editor page

``POST /build`` starts Blender, so it is behind the same origin and read-only
guards as the server's writes. A preset names assets by reference, and every
reference is looked up in the installed library: no path from the request
reaches the file system or Blender's command line except through that lookup.
A pack is installed by its catalogue id alone: the URL, the hash and where it
unpacks come from the catalogue and the configured data directory, never the request.
A guided face's LAM build takes a build's id and a candidate's alone: the portrait
is the one its record keeps, and the pipeline's paths are the editor's own settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.client
import json
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn

import numpy as np
import structlog
from argus_cortex.fs import safe_join, safe_name
from argus_cortex.gpu import GpuLeaseRefused, GpuLeaseTimeout
from argus_cortex.net import is_loopback_host
from argus_cortex.server import WriteGuard, api_token, api_token_required
from argus_cortex.service import DependencyCheck, install_health
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi import Path as InPath
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from argus_mask import __version__, client
from argus_mask.audio import AudioError, decode_wav, read_wav
from argus_mask.backgrounds import PlateError, PlateStore, SceneChoices
from argus_mask.config import (
    AgeSettings,
    EditorSettings,
    LamSettings,
    LikenessSettings,
    PortraitSettings,
    RestSettings,
    Settings,
    SourceSettings,
    SpeechSettings,
    TurnsSettings,
)
from argus_mask.consent import ConsentStore, refusal, service_voice_id, voice_disclosed, voice_of, voice_refusal
from argus_mask.declared import EDITOR_TOKEN
from argus_mask.editor import replies
from argus_mask.editor.age import AgeError, AgeJobs
from argus_mask.editor.age import Busy as ReadingAge
from argus_mask.editor.api import EDITOR_API_VERSION
from argus_mask.editor.broadcast import Broadcasts, RecordOptions, recording_ready
from argus_mask.editor.broadcast import Busy as Broadcasting
from argus_mask.editor.builder import PLACES, Builder, BuildError, Busy, NoPreview, NotOwned, Refused, Taken
from argus_mask.editor.favourites import Favourites
from argus_mask.editor.guided import (
    CannotOverrule,
    Check,
    GuidedError,
    GuidedStore,
    NoSuchBuild,
    NotReady,
    StepResult,
)
from argus_mask.editor.guided import steps as guided_steps
from argus_mask.editor.lam_build import Busy as BuildingHead
from argus_mask.editor.lam_build import LamBuilds, LamError
from argus_mask.editor.library import CLOTHES, AssetLibrary, LibraryError
from argus_mask.editor.likeness import Busy as ScoringLikeness
from argus_mask.editor.likeness import LikenessError, LikenessJobs
from argus_mask.editor.packs import Busy as Installing
from argus_mask.editor.packs import Installs, PackError, load_catalogue
from argus_mask.editor.portrait import Busy as CheckingPortraits
from argus_mask.editor.portrait import PortraitError, PortraitJobs
from argus_mask.editor.preset import MODIFIER_GROUPS, MODIFIERS, PART_DIRS, Preset, one_way
from argus_mask.editor.replies import gives
from argus_mask.editor.rest_fit import Busy as FittingRest
from argus_mask.editor.rest_fit import RestError, RestFits
from argus_mask.editor.rest_sets import LockedExpressions
from argus_mask.editor.save import SaveError
from argus_mask.editor.save import save as save_guided
from argus_mask.editor.scene import SceneError
from argus_mask.editor.scene import choose as choose_scene
from argus_mask.editor.source import Busy as Sourcing
from argus_mask.editor.source import SourceError, SourceJobs, read_portrait_upload
from argus_mask.editor.speech import Busy as MeasuringSpeech
from argus_mask.editor.speech import SpeechError, SpeechJobs
from argus_mask.editor.turns import Busy as MeasuringTurns
from argus_mask.editor.turns import TurnsError, TurnsJobs
from argus_mask.editor.voices import (
    DELIVERIES,
    SOURCES,
    VOICE_ID,
    Generations,
    Retractions,
    VoiceError,
    VoiceStore,
    provenance,
    wav_bytes,
)
from argus_mask.expressions import BUILTIN as EXPRESSION_BUILTIN
from argus_mask.expressions import DEFAULT_SET, ExpressionError, check_set
from argus_mask.faces import MEDIA_TYPES, AliasError, Aliases, FaceError, FaceStore
from argus_mask.gpu import VOICE_MAKE
from argus_mask.gpu import coordinator as gpu_coordinator
from argus_mask.gpu import lease as gpu_lease
from argus_mask.models import (
    CLEARED_KINDS,
    FACE_ID_PATTERN,
    FRAMINGS,
    MASK_VERSION,
    SCENE_NAME_PATTERN,
    FaceManifest,
    LookAlike,
    RestSet,
    is_face_id,
    is_safe_name,
)
from argus_mask.portraits import DEFAULT_STYLE, TEMPLATES
from argus_mask.server.app import VIEWER_DIR, add_scene_routes, install_guards, model_response, read_body
from argus_mask.voice import analyse, assess
from argus_mask.web import open_http, sends

log = structlog.get_logger(__name__)

SERVER_TIMEOUT_S = 3.0


def chime(rate: int = 24000) -> np.ndarray:
    """A short two-note chime, for hearing that a screen plays sound: no voice, nothing to mistake for one."""
    out = []
    for freq, seconds in ((660.0, 0.22), (880.0, 0.34)):
        t = np.arange(int(rate * seconds)) / rate
        env = np.minimum(1, t / 0.01) * np.exp(-t * 6)
        out.append((0.3 * env * np.sin(2 * np.pi * freq * t)).astype(np.float32))
    return np.concatenate([*out, np.zeros(int(rate * 0.15), dtype=np.float32)])


def server_get(base: str, path: str) -> tuple[int | None, dict | list | None, str | None]:
    """GET *path* on the argus-mask server: (status, JSON, why not), never raising."""
    if urllib.parse.urlsplit(base).scheme not in ("http", "https"):  # urllib also opens file:, ftp: and data:
        return None, None, f"{base!r} is not an http(s) address: point the editor at the server with --server-url"
    base = base.rstrip("/")  # a trailing slash plus path's leading slash would be a double slash, often a 404
    try:
        with open_http(f"{base}{path}", timeout=SERVER_TIMEOUT_S) as reply:
            status, body = reply.status, reply.read()
    except urllib.error.HTTPError as exc:
        return exc.code, None, f"{exc.code} {exc.reason}"
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        return (
            None,
            None,
            (
                f"no argus-mask server answers at {base} ({getattr(exc, 'reason', exc)}). Start it (`docker compose up -d`"
                " in the argus-mask checkout, or `argus-mask serve`), or point the editor at it with --server-url"
            ),
        )
    try:
        return status, json.loads(body), None
    except ValueError:  # UnicodeDecodeError is one
        # Something answers, but not as argus-mask does: a proxy's page or another service on that port.
        return (
            None,
            None,
            (
                f"the server at {base}{path} answered {status} with something that is not JSON: it is not an"
                " argus-mask server. Point the editor at argus-mask's own port with --server-url"
            ),
        )


MAX_TEXT = 5000  # characters a broadcast may say: a long paragraph or two


class Favourite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool


def face_row(face: dict) -> dict:
    """A served face as the Broadcast page lists it. A server that predates ``cleared`` is read by its kind.

    ``look`` changes whenever the face's picture would (a re-export's model, a framing edit), so the page's still
    of it is taken again; the page keeps a still only while its ``look`` stays the same."""
    prov = face.get("provenance") or {}
    cleared = prov.get("cleared")
    model = face.get("model") if isinstance(face.get("model"), dict) else {}
    return {
        "id": face["id"],
        "name": face.get("name") or face["id"],
        "kind": prov.get("kind"),
        "cleared": cleared if isinstance(cleared, bool) else prov.get("kind") in CLEARED_KINDS,
        "look": json.dumps([model.get("sha256"), face.get("framing")], sort_keys=True, separators=(",", ":")),
    }


def wav_from_bytes(data: bytes, name: str) -> tuple[np.ndarray, int]:
    """An uploaded WAV file's bytes as ``(mono float32, sample_rate)``; errors name the upload."""
    return decode_wav(data, name)


THUMBS_DIR = ".thumbs"  # the pictures of faces, in the assets root: the server skips dot directories
MAX_THUMB_BYTES = 512 * 1024

RecordSize = Literal["1920x1080", "1280x720", "854x480", "1080x1920"]  # 1080p, 720p, 480p; 1080x1920: the HLD panel
RecordQuality = Literal["low", "medium", "high"]
_RECORDING = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.(mp4|webm|wav|ndjson)")
# The pattern sets no length; 255 is the longest file name the filesystem holds, so the limit refuses nothing new.
_RECORDING_MAX = 255
# By suffix, not mimetypes: it has no .ndjson, and calls a WAV audio/x-wav.
_RECORDING_TYPES = {".mp4": "video/mp4", ".webm": "video/webm", ".wav": "audio/wav", ".ndjson": "application/x-ndjson"}


class Record(BaseModel):
    """Record the broadcast to an MP4, as `argus-mask record` does."""

    model_config = ConfigDict(extra="forbid")
    size: RecordSize = "1280x720"
    quality: RecordQuality = "high"

    def options(self) -> RecordOptions:
        width, height = (int(n) for n in self.size.split("x"))
        return RecordOptions(width=width, height=height, quality=self.quality)


class Say(BaseModel):
    """Everything `argus-mask say` takes, as the Broadcast page sends it."""

    model_config = ConfigDict(extra="forbid")
    face: str = Field(..., pattern=FACE_ID_PATTERN)
    text: str = Field(..., min_length=1, max_length=MAX_TEXT)
    tts_url: str = Field("", max_length=500, description="default: ARGUS_MASK_TTS_URL")
    voice: str = Field("", max_length=200, description="default: ARGUS_MASK_TTS_VOICE")
    params: dict[str, str | int | float | bool] = Field(default_factory=dict, description="-p key=value fields")
    seed: int = Field(0, ge=0, le=2**31 - 1)
    stream: bool = False
    pause: int = Field(300, ge=0, le=10_000, description="ms between sentences; 0 sends the text whole")
    tidy: bool = Field(True, description="numbers as words, short sentences joined, soft edges, even loudness")
    context: bool = Field(False, description="each sentence sent with the one before it as context (experimental)")
    record: Record | None = Field(None, description="also record the broadcast to a file")


class VoiceGenerate(BaseModel):
    """A synthetic candidate: the TTS service's own speaker, or a described voice, reading a script."""

    model_config = ConfigDict(extra="forbid")
    script: str = Field(..., min_length=20, max_length=1500)
    speaker: str = Field("", max_length=40, description="one of the service's own speakers (Miso: 0 or 1)")
    description: str = Field("", max_length=300, description="a described voice, on a service that designs them")
    instruction: str = Field("", max_length=300, description="how to say it, on a service that takes one")
    temperature: float | None = Field(None, ge=0.1, le=1.5)
    tts_url: str = Field("", max_length=500)


class VoiceClip(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sha: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    name: str = Field("clip.wav", max_length=200)
    transcript: str = Field(..., min_length=1, max_length=3000)
    generated: bool = False
    # What made a generated candidate (the TTS service, speaker or description, temperature), kept on its clip:
    # the voice's own generator field is one line, and candidates of one voice may come from different settings.
    generator: str = Field("", max_length=300)


# What voices.provenance() reads of a voice's source. Schema only: it does the refusing, with what to do.
_SOURCE_SCHEMA: dict[str, Any] = {
    "properties": {
        "kind": {"type": "string", "enum": list(SOURCES)},
        "confirmed": {"type": "boolean", "description": "required true, except for a personal voice"},
        "generator": {"type": "string", "description": "generated: what made it"},
        "release_sha256": {
            "type": "string",
            "pattern": "^[0-9a-f]{64}$",
            "description": "consented: the signed release's sha256",
        },
        "speaker": {"type": "string", "description": "consented: the speaker, as the release names them"},
        "origin": {"type": "string", "description": "personal: where the clips come from"},
    },
    "required": ["kind"],
    "allOf": [
        {
            "if": {"properties": {"kind": {"enum": ["generated", "own", "consented"]}}, "required": ["kind"]},
            "then": {"required": ["confirmed"], "properties": {"confirmed": {"const": True}}},
        },
        {
            "if": {"properties": {"kind": {"const": "consented"}}, "required": ["kind"]},
            "then": {
                "required": ["release_sha256", "speaker"],
                "properties": {
                    "release_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    "speaker": {"type": "string", "minLength": 1},
                },
            },
        },
    ],
}

# What voice.assess() reads of each report /voice/check gave. Schema only, as above.
_REPORT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "score": {"type": "integer"},
        "verdict": {"type": "string", "enum": ["good", "usable", "not suitable"]},
        "metrics": {
            "type": "object",
            "properties": {
                "speech_seconds": {"type": "number"},
                "speech_dbfs": {"type": ["number", "null"]},
                "pitch_hz": {"type": ["number", "null"]},
            },
        },
        "checks": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["metrics"],
}


class VoiceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(..., pattern=VOICE_ID)
    name: str = Field(..., min_length=1, max_length=80)
    delivery: Literal[DELIVERIES] = "neutral"  # type: ignore[valid-type]
    clips: list[VoiceClip] = Field(..., min_length=1, max_length=5)
    source: dict = Field(
        ...,
        description="kind (generated, own, consented, personal), and what made it, the release, or where from",
        json_schema_extra=_SOURCE_SCHEMA,
    )
    tts_url: str = Field("", max_length=500)


class VoiceTry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voice: str = Field(..., min_length=1, max_length=200)
    text: str = Field(..., min_length=1, max_length=600)
    temperature: float | None = Field(None, ge=0.1, le=1.5)
    tidy: bool = True
    tts_url: str = Field("", max_length=500)


class SceneChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene: str | None = Field(
        None, pattern=SCENE_NAME_PATTERN, description="a scene's name (GET /scenes); null: a plain background"
    )
    shot: Literal["close", "wide"] | None = Field(None, description="a splat head's shot; null: the background's")


class RestChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    set: str | None = Field(None, pattern=FACE_ID_PATTERN, description="a rest set's name; null: the default")


class RestDefine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weights: dict[str, Annotated[float, Field(ge=0.0, le=1.0)]] = Field(default_factory=dict, max_length=52)
    life: float = Field(1.0, ge=0.0, le=2.0)


class LamBuild(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Also search the head's FLAME shape against the portrait (lam/fit_shape.py): about ten minutes more.
    fit_shape: bool = False


class GuidedCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., pattern=FACE_ID_PATTERN)
    name: str = Field("", max_length=80)


class SourceGenerate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    age: int = Field(..., ge=18, le=120)
    hair: str = Field("", max_length=200)
    clothes: str = Field("", max_length=200)
    eyes: str = Field("", max_length=200)
    description: str = Field("", max_length=500)
    style: str = Field(DEFAULT_STYLE, max_length=40)
    seeds: str = Field(..., min_length=1, max_length=200)


class SourcePick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_id: str = Field(..., min_length=1, max_length=200)


class SourceRestyle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style: str = Field(DEFAULT_STYLE, max_length=40)
    seed: int | None = Field(None, ge=0)
    denoise: float | None = Field(None, ge=0.05, le=1.0)


class PortraitRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[str] | None = Field(None, description="subset to check; default: every candidate with a source")


class GuidedPick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate: str = Field(..., pattern=FACE_ID_PATTERN)


class GuidedScene(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: str | None = Field(
        None, pattern=SCENE_NAME_PATTERN, description="a scene's name (GET /scenes); null: a plain background"
    )
    shot: Literal["close", "wide"] | None = Field(None, description="a splat head's shot; null: the background's")


class GuidedLookAlike(BaseModel):
    model_config = ConfigDict(extra="forbid")

    who: str = Field(..., min_length=1, max_length=200)
    at: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)
    how: str = Field(..., min_length=1, max_length=500)
    found: str = Field(..., min_length=1, max_length=2000)

    @field_validator("at")
    @classmethod
    def _a_real_day(cls, value: str) -> str:
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{value} is not a day in the calendar: give the day of the check as YYYY-MM-DD") from None
        return value


class GuidedSave(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field("", max_length=80)
    notes: str = Field("", max_length=4000)
    lookalike: GuidedLookAlike | None = None


class GuidedOverrule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step: str = Field(..., min_length=1, max_length=64)
    check: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=1, max_length=2000)


class AliasTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    face: str = Field(..., pattern=FACE_ID_PATTERN)


class Rename(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(None, pattern=FACE_ID_PATTERN)
    name: str | None = Field(None, min_length=1, max_length=80)


PAGE_DIR = Path(__file__).resolve().parent / "page"


def takes(media: str) -> dict[str, Any]:
    """Route options for a body read raw from the request, which FastAPI leaves out of OpenAPI."""
    content = {media: {"schema": {"type": "string", "format": "binary"}}}
    return {"openapi_extra": {"requestBody": {"required": True, "content": content}}}


def create_editor_app(
    settings: Settings | None = None,
    editor: EditorSettings | None = None,
    *,
    builder: Builder | None = None,
    packs: Installs | None = None,
    gpu: Any = None,  # noqa: ANN401 - a cortex GpuCoordinator; by default the one ARGUS_GPU_COORDINATOR names
    lam: LamBuilds | None = None,
    likeness: LikenessJobs | None = None,
    rest: RestFits | None = None,
    source: SourceJobs | None = None,
    portrait: PortraitJobs | None = None,
    turns: TurnsJobs | None = None,
    speech: SpeechJobs | None = None,
    age: AgeJobs | None = None,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    ed = editor or EditorSettings.from_env()
    library = AssetLibrary(ed.data_dir)
    builder = builder or Builder(
        blender=ed.blender,
        blender_user=ed.blender_user,
        library=library,
        assets_dir=cfg.assets_dir,
        timeout_s=ed.build_timeout_s,
        cache_size=ed.build_cache,
    )
    store = FaceStore(cfg.assets_dir)
    consents = ConsentStore(cfg.assets_dir)
    aliases = Aliases(store)
    expressions = LockedExpressions(cfg.assets_dir)
    plates = PlateStore(cfg.assets_dir)
    scene_choices = SceneChoices(cfg.assets_dir, plates)
    previews = FaceStore(builder.preview_dir)
    guided = GuidedStore(cfg.assets_dir)
    broadcasts = Broadcasts(ed.server_url, ed.recordings_dir)
    favourites = Favourites(builder.assets_dir)
    voice_store = VoiceStore(ed.voices_dir)
    gpu = gpu if gpu is not None else gpu_coordinator()
    generations = Generations(voice_store, gpu)
    retractions = Retractions(cfg.assets_dir, ed.voices_dir, store.clock, read_only=cfg.read_only)
    lam = lam or LamBuilds(guided, LamSettings.from_env(), gpu)
    likeness = likeness or LikenessJobs(guided, LikenessSettings.from_env())
    rest = rest or RestFits(guided, RestSettings.from_env())
    source = source or SourceJobs(guided, SourceSettings.from_env(), consents)
    portrait = portrait or PortraitJobs(guided, PortraitSettings.from_env())
    turns = turns or TurnsJobs(guided, TurnsSettings.from_env())
    speech = speech or SpeechJobs(guided, SpeechSettings.from_env(), assets=cfg.assets_dir)
    age = age or AgeJobs(guided, AgeSettings.from_env())
    making = asyncio.Lock()  # one voice made at a time: two of the same id must not both pass the checks
    packs = packs or Installs(ed.data_dir, load_catalogue())

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        retractions.start()
        yield
        await retractions.stop()
        await broadcasts.stop_all()
        await generations.stop_all()
        await packs.stop_all()
        await lam.stop_all()
        await likeness.stop_all()
        await rest.stop_all()
        await source.stop_all()
        await portrait.stop_all()
        await turns.stop_all()
        await speech.stop_all()
        await age.stop_all()

    # The version is the API's own (editor/api.py), not the package's: /health carries both.
    # With ARGUS_MASK_EDITOR_TOKEN set, every route that is not a read needs it, one added later too. Unset, an
    # editor on loopback is open to its own pages and to scripts, and refuses a UI on another origin (below); one on
    # any other address refuses every change.
    app = FastAPI(
        title="Argus Mask face editor",
        version=EDITOR_API_VERSION,
        lifespan=lifespan,
        dependencies=[Depends(api_token(EDITOR_TOKEN, open_without_token=is_loopback_host(ed.host)))],
    )
    app.state.builder = builder

    def ui_without_token(_scope: Any, headers: Any) -> str | None:  # noqa: ANN401 - a cortex Refuse
        origin = headers.get("origin")
        if origin in ed.ui_origins and not api_token_required(EDITOR_TOKEN, open_without_token=True):
            return (
                f"a UI at {origin} may change things here only with a token, and the editor has none: "
                "set ARGUS_MASK_EDITOR_TOKEN on the editor and restart it"
            )
        return None

    app.add_middleware(WriteGuard, refuse=ui_without_token)
    origin_refusal = install_guards(app, cfg, ed.ui_origins)

    @app.middleware("http")
    async def ask_again(request: Request, call_next: Any) -> Response:
        """The pages and their scripts are checked on every load (a 304 when unchanged). With no header a browser
        guesses how long to keep them, and runs an old script against a newer editor."""
        reply = await call_next(request)
        if request.method == "GET" and request.url.path.endswith(("/", ".html", ".js", ".json")):
            reply.headers.setdefault("Cache-Control", "no-cache")
        return reply

    async def own_health() -> dict:
        reason = await asyncio.to_thread(builder.check)
        return {
            "ready": reason is None,
            "reason": reason,
            "building": builder.busy,
            "api_token_required": api_token_required(EDITOR_TOKEN, open_without_token=is_loopback_host(ed.host)),
        }

    async def revoked_voices() -> DependencyCheck:
        left = len(await asyncio.to_thread(retractions.left))
        detail = f"{left} revoked voice(s) still on a TTS service: see the Voices page" if left else None
        return DependencyCheck(ok=not left, detail=detail)

    # GET /health: cortex's ServiceHealth with the editor's own fields beside it (ready: whether a build can run).
    install_health(
        app,
        service="argus-mask",
        version=__version__,
        wire={"mask_version": MASK_VERSION, "editor_api": EDITOR_API_VERSION},
        capabilities=("editor",),
        checks={"revoked_voices": revoked_voices},
        read_only=cfg.read_only,
        extra=own_health,
    )

    @app.get("/library", **gives(dict[str, list[replies.Asset]]))
    def assets() -> dict[str, list[dict]]:
        return {part: [a.public() for a in found] for part, found in builder.library.scan().items()}

    @app.get("/library/{part}/{name}/thumb", **sends("image/png"))
    def thumb(part: str, name: str) -> FileResponse:
        asset = builder.library.find(part, name) if part in PART_DIRS or part == CLOTHES else None
        if asset is None or asset.thumb is None:
            raise HTTPException(404, "no thumbnail")
        return FileResponse(asset.thumb, media_type="image/png")

    # ---- asset packs: the community's packs, from the checked-in catalogue, installed by id ------------

    @app.get("/packs", **gives(replies.Packs))
    def pack_list() -> dict:
        return {
            "data_dir": str(packs.data_dir) if packs.data_dir else None,
            "ready": packs.ready,
            "packs": packs.listing(),
            "jobs": [j.public() for j in packs.jobs.values() if j.running],
        }

    @app.post("/packs/{pack_id}/install", **gives(replies.PackInstall))
    async def pack_install(pack_id: str) -> dict:
        try:
            job = packs.start(pack_id)
        except Installing as exc:
            raise HTTPException(409, str(exc)) from exc
        except PackError as exc:
            raise HTTPException(404 if pack_id not in packs.catalogue else 422, str(exc)) from exc
        log.info("pack_install", pack=pack_id)
        return job.public()

    @app.get("/packs/jobs/{job_id}", **gives(replies.PackInstall))
    def pack_job(job_id: str) -> dict:
        job = packs.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "no such install")
        return job.public()

    @app.get("/modifiers", **gives(replies.Modifiers))
    def modifiers() -> dict:
        return {
            "groups": MODIFIER_GROUPS,
            "modifiers": [
                {
                    "name": m["name"],
                    "group": m["group"],
                    "label": m["label"],
                    "min": 0.0 if one_way(m["name"]) else -1.0,
                    "ends": m.get("ends") or [],
                }
                for m in MODIFIERS.values()
            ],
        }

    @app.get("/presets", **gives(list[replies.PresetRow]))
    def presets() -> list[dict]:
        return [{**e, "preset": e["preset"].model_dump(mode="json", exclude_none=True)} for e in builder.presets()]

    def find_face(face_id: str, where: str | None) -> tuple[FaceManifest, Path]:
        """A preview (the editor's own), or a face in the assets root: the same ones the server serves."""
        if where not in (None, "preview", "export"):
            raise HTTPException(422, "from is preview or export")
        preview = where == "preview" or (where is None and builder.previewed(face_id))
        faces = previews if preview else store
        try:
            return faces.load(face_id)
        except FaceError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/face/{face_id}", response_model=FaceManifest)
    def face(face_id: str, where: str | None = Query(None, alias="from")) -> FaceManifest:
        return find_face(face_id, where)[0]

    @app.get("/face/{face_id}/model", **sends(*MEDIA_TYPES.values()))
    def face_model(
        face_id: str,
        where: str | None = Query(None, alias="from"),
        framing: str = Query("head", pattern="^(" + "|".join(FRAMINGS) + ")$"),
    ) -> FileResponse:
        manifest, path = find_face(face_id, where)
        found = manifest.framed(framing)
        if found is None:
            raise HTTPException(404, f"face {face_id!r} has no {framing} framing")
        return model_response(found[0], path.parent / found[0].file)

    @app.get("/face/{face_id}/model/{file}", **sends(*MEDIA_TYPES.values()))
    def face_model_named(
        face_id: str,
        file: Annotated[str, InPath(description="a model file the face's manifest names; any other name is a 404")],
        where: str | None = Query(None, alias="from"),
    ) -> FileResponse:
        # A model under its own name (the splat renderer wants a URL ending .zip): only a file the manifest names.
        manifest, path = find_face(face_id, where)
        models = {m.file: m for m in (manifest.model, *(f.model for f in manifest.framings.values()))}
        if file not in models:
            raise HTTPException(404, f"face {face_id!r} has no file {file!r}")
        return model_response(models[file], path.parent / file)

    @app.post("/build", **gives(replies.Built))
    async def build(preset: Preset) -> dict:
        try:
            result = await builder.build(preset)
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc
        except NotOwned as exc:
            raise HTTPException(409, str(exc)) from exc
        except (LibraryError, Refused) as exc:
            raise HTTPException(422, str(exc)) from exc
        except BuildError as exc:
            log.warning("build_failed", face=preset.id, reason=str(exc))
            raise HTTPException(500, str(exc)) from exc
        recipe = result.recipe
        return {
            "manifest": result.manifest.model_dump(mode="json"),
            "seconds": result.seconds,
            "triangles": recipe.get("triangles_total"),
            "bytes": recipe.get("bytes"),
            "age_years": preset.age_years(),
            "key": result.key,
            "cached": result.cached,
        }

    @app.post("/export/{face_id}", **gives(replies.Exported))
    async def export(face_id: str) -> dict:
        if face_id in aliases.raw():
            raise HTTPException(409, f"{face_id!r} is an alias: a face under that id would hide it; remove it first")
        try:
            manifest = await builder.export(face_id)
        except NoPreview as exc:
            raise HTTPException(404, str(exc)) from exc
        except (Busy, NotOwned) as exc:
            raise HTTPException(409, str(exc)) from exc
        except (BuildError, OSError) as exc:
            log.warning("export_failed", face=face_id, reason=str(exc))
            raise HTTPException(500, f"export failed: {exc}") from exc
        return {"manifest": manifest.model_dump(mode="json"), "path": face_id}

    def from_cache(key: str) -> tuple[FaceManifest, Path]:
        found = builder.cached_face(key)
        if found is None:
            raise HTTPException(404, "that build is no longer in the cache")
        return found

    @app.get("/cache/{key}", response_model=FaceManifest)
    def cache_manifest(key: str) -> FaceManifest:
        return from_cache(key)[0]

    @app.get("/cache/{key}/model", **sends(*MEDIA_TYPES.values()))
    def cache_model(key: str) -> FileResponse:
        manifest, path = from_cache(key)
        # The key names what the build was made from, so its model never changes: cache it hard.
        # A splat head is a zip; the same map /face/{id}/model uses, or a client caches the wrong type.
        return FileResponse(
            path,
            media_type=MEDIA_TYPES[manifest.model.format],
            headers={"Cache-Control": "private, max-age=86400, immutable"},
        )

    def thumb_path(face_id: str, where: str) -> tuple[FaceManifest, Path]:
        """Where a face's picture is kept: named by its model and framing, so a re-export is pictured again. The
        face is loaded first, so one the editor would not serve has no picture either."""
        manifest = find_face(face_id, where)[0]
        look = manifest.model_dump(mode="json", include={"model", "framing"})
        key = hashlib.sha256(json.dumps(look, sort_keys=True).encode()).hexdigest()[:16]
        return manifest, builder.assets_dir / THUMBS_DIR / manifest.id / f"{where}-{key}.jpg"

    @app.get("/thumb/{face_id}", **sends("image/jpeg"))
    def face_thumb(face_id: str, where: str = Query("export", alias="from")) -> FileResponse:
        path = thumb_path(face_id, where)[1]
        if not path.is_file():
            raise HTTPException(404, f"no picture of {face_id!r} yet")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, no-cache"})

    @app.put("/thumb/{face_id}", status_code=204, **takes("image/jpeg"))
    async def store_thumb(
        face_id: str, request: Request, model: str = Query(...), where: str = Query("export", alias="from")
    ) -> None:
        manifest, path = thumb_path(face_id, where)
        if model != manifest.model.sha256:
            raise HTTPException(409, f"{face_id!r} changed since this picture was taken: reload the page")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_THUMB_BYTES:
                raise HTTPException(413, f"a picture is at most {MAX_THUMB_BYTES} bytes: send a smaller JPEG")
        if not data.startswith(b"\xff\xd8\xff"):
            raise HTTPException(422, "a picture is a JPEG: send image/jpeg")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_name(f".{uuid.uuid4().hex}.part")
            part.write_bytes(data)
            part.replace(path)
            # one face's own folder, at most a picture for each of preview and export
            for old in path.parent.glob(f"{where}-*.jpg"):  # nosemgrep: handler-scans-all
                if old != path:
                    old.unlink(missing_ok=True)
        except OSError as exc:
            raise HTTPException(500, f"the picture was not saved: {exc}: check the assets folder is writable") from exc

    @app.put("/favourites/{face_id}", status_code=204)
    async def favourite(face_id: str, change: Favourite) -> None:
        if change.on:
            find_face(face_id, "export")
        try:
            favourites.set(face_id, change.on)
        except OSError as exc:
            raise HTTPException(500, f"the star was not saved: {exc}: check the assets folder is writable") from exc

    @app.get("/saved", **gives(list[replies.SavedFace]))
    def saved() -> list[dict]:
        return builder.saved()

    @app.get("/saved/{face_id}/preset", **gives(Preset))
    def saved_preset(face_id: str, where: str = Query("preview", alias="from")) -> dict:
        if where not in PLACES:
            raise HTTPException(422, "from is preview or export")
        preset = builder.preset_in(face_id, where)
        if preset is None:
            raise HTTPException(404, f"no preset for {face_id!r} in the {where}")
        return preset.model_dump(mode="json", exclude_none=True)

    @app.post("/saved/{face_id}/rename", **gives(replies.Renamed))
    async def rename(face_id: str, change: Rename) -> dict:
        if change.id is None and change.name is None:
            raise HTTPException(422, "give a new id, a new name, or both")
        if change.id is not None and change.id != face_id and change.id in aliases.raw():
            raise HTTPException(409, f"{change.id!r} is an alias: a face under that id would hide it")
        try:
            new_id = await builder.rename(face_id, new_id=change.id, name=change.name)
        except NoPreview as exc:
            raise HTTPException(404, str(exc)) from exc
        except (Busy, NotOwned, Taken) as exc:
            raise HTTPException(409, str(exc)) from exc
        except (BuildError, OSError, ValueError) as exc:
            raise HTTPException(500, f"rename failed: {exc}") from exc
        if new_id != face_id:
            try:
                aliases.repoint(face_id, new_id)  # an alias follows its face to the new id
            except OSError as exc:
                raise HTTPException(
                    500, f"renamed to {new_id!r}, but {aliases.path.name} was not updated: {exc}"
                ) from exc
            try:
                expressions.repoint(face_id, new_id)  # and so does its rest set
            except OSError as exc:
                raise HTTPException(
                    500, f"renamed to {new_id!r}, but {expressions.path.name} was not updated: {exc}"
                ) from exc
            try:
                scene_choices.repoint(face_id, new_id)  # and its backdrop
            except OSError as exc:
                raise HTTPException(
                    500, f"renamed to {new_id!r}, but {scene_choices.path.name} was not updated: {exc}"
                ) from exc
            try:
                favourites.repoint(face_id, new_id)  # and its star
            except OSError as exc:
                raise HTTPException(
                    500, f"renamed to {new_id!r}, but {favourites.path.name} was not updated: {exc}"
                ) from exc
        return {"id": new_id}

    @app.delete("/saved/{face_id}", **gives(replies.Deleted))
    async def delete(
        face_id: str, where: str | None = Query(None, alias="from"), any_face: bool = Query(False, alias="any")
    ) -> dict:
        if where not in (None, *PLACES):
            raise HTTPException(422, "from is preview or export")
        if where in (None, "export") and (names := aliases.pointing_at(face_id)):
            raise HTTPException(
                409,
                f"{', '.join(names)} {'points' if len(names) == 1 else 'point'} at {face_id}: point it elsewhere first",
            )
        try:
            trash = await builder.delete(face_id, (where,) if where else PLACES, any_face=any_face)
        except NoPreview as exc:
            raise HTTPException(404, str(exc)) from exc
        except (Busy, NotOwned) as exc:
            raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"delete failed: {exc}") from exc
        if where in (None, "export"):
            with contextlib.suppress(OSError):  # the face is gone; a stale choice is ignored anyway
                expressions.repoint(face_id, None)
            with contextlib.suppress(OSError):
                scene_choices.repoint(face_id, None)
            with contextlib.suppress(OSError):
                favourites.repoint(face_id, None)
        thumbs = safe_join(builder.assets_dir / THUMBS_DIR, safe_name(face_id))
        shutil.rmtree(thumbs, ignore_errors=True)  # drawn again if it comes back
        return {"trash": str(trash)}

    # ---- guided faces: the build record of each (#163). Read here; each step's own routes write it. -----

    @app.get("/guided", **gives(replies.GuidedList))
    def guided_builds() -> dict:
        builds, unreadable = guided.scan()
        return {
            "builds": [b.summary() for b in builds],
            "refused": unreadable,
            "steps": guided_steps(),
            "source": source.state(),
            "portrait": portrait.state(),
            "lam": lam.state(),  # whether a head can be built here, why not, and the builds running or queued
            "likeness": likeness.state(),
            "rest": rest.state(),
            "turns": turns.state(),
            "speech": speech.state(),
            "age": age.state(),
            "styles": sorted(TEMPLATES),
        }

    @app.post("/guided", **gives(replies.GuidedView))
    def guided_create(req: GuidedCreate) -> dict:
        try:
            return guided.create(req.id, req.name).view()
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/guided/darkroom/records", **gives(replies.DarkroomRecords))
    def guided_darkroom_records(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)) -> dict:
        try:
            return source.list_records(page=page, page_size=page_size)
        except SourceError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/guided/darkroom/records/{record_id}", **gives(replies.DarkroomRecord))
    def guided_darkroom_record(record_id: str) -> dict:
        try:
            return source.get_record(record_id)
        except SourceError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/guided/{build_id}", **gives(replies.GuidedView))
    def guided_build(build_id: str) -> dict:
        try:
            return guided.load(build_id).view()
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/guided/{build_id}/pick", **gives(StepResult))
    def guided_pick(build_id: str, req: GuidedPick) -> dict:
        """Choose a candidate (step 5 of #163). Needs every eval settled for that candidate."""
        try:
            kept = guided.put(
                build_id,
                StepResult(
                    step="pick",
                    candidate=req.candidate,
                    checks=[Check(name="pick", verdict="passed")],
                ),
            )
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except NotReady as exc:
            raise HTTPException(409, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("guided_pick", build=build_id, candidate=req.candidate)
        return kept.model_dump(mode="json")

    @app.post("/guided/{build_id}/scene", **gives(StepResult))
    def guided_scene(build_id: str, req: GuidedScene) -> dict:
        """Background and shot for the picked head (#175). Bright floor on a plate is an advisory."""
        try:
            kept = choose_scene(guided, plates, build_id, scene=req.scene, shot=req.shot)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except NotReady as exc:
            raise HTTPException(409, str(exc)) from exc
        except SceneError as exc:
            raise HTTPException(422, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        return kept.model_dump(mode="json")

    @app.post("/guided/{build_id}/save", **gives(StepResult))
    def guided_save(build_id: str, req: GuidedSave | None = None) -> dict:
        """Write the picked head into the assets root (#176). Needs settled pick and scene."""
        req = req or GuidedSave()
        lookalike = LookAlike.model_validate(req.lookalike.model_dump(mode="json")) if req.lookalike else None
        try:
            kept = save_guided(
                guided,
                assets_dir=cfg.assets_dir,
                expressions=expressions,
                scenes=scene_choices,
                build_id=build_id,
                name=req.name,
                lookalike=lookalike,
                notes=req.notes,
            )
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except NotReady as exc:
            raise HTTPException(409, str(exc)) from exc
        except (NotOwned, Taken) as exc:
            raise HTTPException(409, str(exc)) from exc
        except SaveError as exc:
            raise HTTPException(422, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        return kept.model_dump(mode="json")

    @app.post("/guided/{build_id}/overrule", **gives(StepResult))
    def guided_overrule_face(build_id: str, req: GuidedOverrule) -> dict:
        """Overrule an advisory on a face step (scene, …). Only advisories; reason required."""
        try:
            kept = guided.overrule(build_id, req.step, req.check, req.reason, candidate=None)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except CannotOverrule as exc:
            raise HTTPException(409, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("guided_overrule", build=build_id, step=req.step, check=req.check)
        return kept.model_dump(mode="json")

    @app.post("/guided/{build_id}/candidates/{candidate}/overrule", **gives(StepResult))
    def guided_overrule(build_id: str, candidate: str, req: GuidedOverrule) -> dict:
        """Overrule an advisory on a candidate step (#166). Only advisories; reason required."""
        try:
            kept = guided.overrule(build_id, req.step, req.check, req.reason, candidate=candidate)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except CannotOverrule as exc:
            raise HTTPException(409, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("guided_overrule", build=build_id, candidate=candidate, step=req.step, check=req.check)
        return kept.model_dump(mode="json")

    def _guided_known_files(build_id: str) -> set[str]:
        record = guided.load(build_id)
        known: set[str] = set()
        for result in record.results:
            for art in [*result.inputs, *result.outputs]:
                if art.file:
                    known.add(art.file)
        return known

    @app.get("/guided/{build_id}/file/{file_path:path}", **sends("image/png", "application/octet-stream"))
    def guided_file(
        build_id: str,
        file_path: Annotated[
            str, InPath(description="a file the build's record names, by its path there; any other path is a 404")
        ],
    ) -> FileResponse:
        """A file a step kept under this build (portrait, render, rest shot, …)."""
        try:
            if file_path not in _guided_known_files(build_id):
                raise HTTPException(404, "no such guided file")
            path = guided.path(build_id, file_path)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not path.is_file():
            raise HTTPException(404, "file missing on disk")
        media = "image/png" if path.suffix.lower() == ".png" else "application/octet-stream"
        return FileResponse(path, media_type=media, headers={"Cache-Control": "private, max-age=60"})

    @app.get("/guided/{build_id}/candidates/{candidate}/head.zip", **sends("application/zip"))
    def guided_head_zip(build_id: str, candidate: str) -> FileResponse:
        """The built LAM head, for the guided page's Stage preview (#174)."""
        try:
            record = guided.load(build_id)
            build = record.get("build", candidate)
            head = next((a for a in (build.outputs if build else []) if a.name == "head" and a.file), None)
            if head is None:
                raise HTTPException(404, f"{candidate} has no head")
            path = guided.path(build_id, head.file)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not path.is_file():
            raise HTTPException(404, "head missing on disk")
        return FileResponse(
            path,
            media_type="application/zip",
            filename=f"{candidate}.zip",
            headers={"Cache-Control": "private, max-age=60"},
        )

    @app.post("/guided/{build_id}/source/generate", **gives(replies.SourceJob))
    async def guided_source_generate(build_id: str, req: SourceGenerate) -> dict:
        """Generate a batch of source portraits through darkroom (#167). Answers at once, with the job."""
        if req.style not in TEMPLATES:
            raise HTTPException(422, f"{req.style!r} is not a portrait style: {', '.join(sorted(TEMPLATES))}")
        try:
            job = source.start_generate(
                build_id,
                age=req.age,
                hair=req.hair,
                clothes=req.clothes,
                eyes=req.eyes,
                description=req.description,
                style=req.style,
                seed_text=req.seeds,
            )
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except Sourcing as exc:
            raise HTTPException(409, str(exc)) from exc
        except SourceError as exc:
            raise HTTPException(422, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("source_generate_asked", build=build_id, style=req.style, seeds=req.seeds)
        return job.public()

    @app.post("/guided/{build_id}/candidates/{candidate}/source/pick", **gives(StepResult))
    def guided_source_pick(build_id: str, candidate: str, req: SourcePick) -> dict:
        try:
            result = source.pick(build_id, candidate, req.record_id)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except SourceError as exc:
            raise HTTPException(422, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("source_pick", build=build_id, candidate=candidate, record=req.record_id)
        return result.model_dump(mode="json")

    @app.post("/guided/{build_id}/candidates/{candidate}/source/upload", **gives(StepResult))
    async def guided_source_upload(
        build_id: str,
        candidate: str,
        file: UploadFile = File(...),
        kind: str = Form(...),
        record_id: str = Form(""),
        subject: str = Form(""),
        release_sha256: str = Form(""),
        source_text: str = Form("", alias="source"),
        license: str = Form(""),  # noqa: A002
    ) -> dict:
        if kind not in ("personal", "synthetic", "consented"):
            raise HTTPException(422, f"{kind!r} is not a provenance kind an upload may declare")
        try:
            data = await read_portrait_upload(file)
            result = source.upload(
                build_id,
                candidate,
                data,
                kind=kind,  # type: ignore[arg-type]
                record_id=record_id,
                subject=subject,
                release_sha256=release_sha256 or None,
                source=source_text,
                license=license,
            )
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except SourceError as exc:
            status = 413 if "at most" in str(exc).lower() or "too large" in str(exc).lower() else 422
            raise HTTPException(status, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("source_upload", build=build_id, candidate=candidate, kind=kind)
        return result.model_dump(mode="json")

    @app.post("/guided/{build_id}/candidates/{candidate}/source/restyle", **gives(replies.SourceJob))
    async def guided_source_restyle(build_id: str, candidate: str, req: SourceRestyle | None = None) -> dict:
        req = req or SourceRestyle()
        if req.style not in TEMPLATES:
            raise HTTPException(422, f"{req.style!r} is not a portrait style: {', '.join(sorted(TEMPLATES))}")
        try:
            job = source.start_restyle(build_id, candidate, style=req.style, seed=req.seed, denoise=req.denoise)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except Sourcing as exc:
            raise HTTPException(409, str(exc)) from exc
        except SourceError as exc:
            raise HTTPException(422, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("source_restyle_asked", build=build_id, candidate=candidate, style=req.style)
        return job.public()

    @app.post("/guided/{build_id}/portrait", **gives(replies.PortraitJob))
    async def guided_portrait_check(build_id: str, req: PortraitRun | None = None) -> dict:
        """Run portrait checks on source candidates before any GPU time (#168). Answers with the job."""
        try:
            job = portrait.start(build_id, candidates=req.candidates if req else None)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except (NotReady, CheckingPortraits) as exc:
            raise HTTPException(409, str(exc)) from exc
        except PortraitError as exc:
            raise HTTPException(422, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("portrait_checks_asked", build=build_id, n=len(job.candidates))
        return job.public()

    @app.get("/guided/{build_id}/portrait", **gives(replies.PortraitRanking))
    def guided_portrait_ranking(build_id: str) -> dict:
        """The build's candidates ranked by how the portrait checks went (#168)."""
        try:
            return {"ranking": portrait.ranking_of(build_id), **portrait.state()}
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/guided/{build_id}/candidates/{candidate}/build", **gives(replies.BuildJob))
    async def guided_lam_build(build_id: str, candidate: str, req: LamBuild | None = None) -> dict:
        """Build a candidate's head from the portrait its record keeps (#155). Answers at once, with the job."""
        try:
            job = lam.start(build_id, candidate, fit_shape=bool(req and req.fit_shape))
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except (NotReady, BuildingHead) as exc:
            raise HTTPException(409, str(exc)) from exc
        except LamError as exc:
            raise HTTPException(503, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("lam_build_asked", build=build_id, candidate=candidate, fit_shape=job.fit_shape)
        return job.public()

    @app.post("/guided/{build_id}/candidates/{candidate}/likeness", **gives(replies.LikenessJob))
    async def guided_likeness(build_id: str, candidate: str) -> dict:
        """Score a candidate's head against its portrait (#169). Answers at once, with the job."""
        try:
            job = likeness.start(build_id, candidate)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except (NotReady, ScoringLikeness) as exc:
            raise HTTPException(409, str(exc)) from exc
        except LikenessError as exc:
            raise HTTPException(503, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("likeness_asked", build=build_id, candidate=candidate)
        return job.public()

    @app.post("/guided/{build_id}/candidates/{candidate}/turns", **gives(replies.TurnsJob))
    async def guided_turns(build_id: str, candidate: str) -> dict:
        """Measure how far a head turns before the hairline or temples give out (#170)."""
        try:
            job = turns.start(build_id, candidate)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except (NotReady, MeasuringTurns) as exc:
            raise HTTPException(409, str(exc)) from exc
        except TurnsError as exc:
            raise HTTPException(503, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("turns_asked", build=build_id, candidate=candidate)
        return job.public()

    @app.post("/guided/{build_id}/candidates/{candidate}/speech", **gives(replies.SpeechJob))
    async def guided_speech(build_id: str, candidate: str) -> dict:
        """Score the mouth in speech against a reference head (#171)."""
        try:
            job = speech.start(build_id, candidate)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except (NotReady, MeasuringSpeech) as exc:
            raise HTTPException(409, str(exc)) from exc
        except SpeechError as exc:
            raise HTTPException(503, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("speech_asked", build=build_id, candidate=candidate)
        return job.public()

    @app.post("/guided/{build_id}/candidates/{candidate}/age", **gives(replies.AgeJob))
    async def guided_age(build_id: str, candidate: str) -> dict:
        """Apparent age of the head against its portrait (#172)."""
        try:
            job = age.start(build_id, candidate)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except (NotReady, ReadingAge) as exc:
            raise HTTPException(409, str(exc)) from exc
        except AgeError as exc:
            raise HTTPException(503, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("age_asked", build=build_id, candidate=candidate)
        return job.public()

    @app.post("/guided/{build_id}/candidates/{candidate}/rest", **gives(replies.RestJob))
    async def guided_rest(build_id: str, candidate: str) -> dict:
        """Fit a candidate's rest set to its portrait (#169). Answers at once, with the job."""
        try:
            job = rest.start(build_id, candidate)
        except NoSuchBuild as exc:
            raise HTTPException(404, str(exc)) from exc
        except (NotReady, FittingRest) as exc:
            raise HTTPException(409, str(exc)) from exc
        except RestError as exc:
            raise HTTPException(503, str(exc)) from exc
        except GuidedError as exc:
            raise HTTPException(422, str(exc)) from exc
        log.info("rest_fit_asked", build=build_id, candidate=candidate)
        return job.public()

    def guided_job_of(build_id: str, job_id: str) -> Any:  # noqa: ANN401 - guided step jobs
        for pool in (
            source.jobs,
            portrait.jobs,
            lam.jobs,
            likeness.jobs,
            turns.jobs,
            speech.jobs,
            age.jobs,
            rest.jobs,
        ):
            job = pool.get(job_id)
            if job is not None and job.build_id == build_id:
                return job
        raise HTTPException(404, "no such guided job")

    @app.get("/guided/{build_id}/jobs/{job_id}", **gives(replies.GuidedJob))
    def guided_job(build_id: str, job_id: str) -> dict:
        return guided_job_of(build_id, job_id).public()

    @app.post("/guided/{build_id}/jobs/{job_id}/stop", **gives(replies.GuidedJob))
    async def guided_job_stop(build_id: str, job_id: str) -> dict:
        job = guided_job_of(build_id, job_id)
        if job_id in source.jobs:
            await source.stop(job_id)
        elif job_id in portrait.jobs:
            await portrait.stop(job_id)
        elif job_id in lam.jobs:
            await lam.stop(job_id)
        elif job_id in likeness.jobs:
            await likeness.stop(job_id)
        elif job_id in turns.jobs:
            await turns.stop(job_id)
        elif job_id in speech.jobs:
            await speech.stop(job_id)
        elif job_id in age.jobs:
            await age.stop(job_id)
        else:
            await rest.stop(job_id)
        return job.public()

    # ---- backdrops: the scene each face shows by default, kept in the assets' scenes.json ----------------

    add_scene_routes(app, plates)  # the server's own /scenes and /scene/{name}/..., for the previews

    @app.get("/scenes/faces")
    def scene_choice_list() -> dict[str, str]:
        return scene_choices.choices()

    @app.get("/scenes/shots")
    def shot_choice_list() -> dict[str, str]:
        """Each splat face's chosen shot (close or wide); a face not listed takes the one its background suits."""
        return scene_choices.shots()

    @app.put("/scenes/faces/{face_id}", **gives(replies.SceneChosen))
    def scene_choose(face_id: str, choice: SceneChoice) -> dict:
        """Which backdrop a face shows when a screen does not ask for one. Screens pick it up on their next load."""
        if not is_face_id(face_id):
            raise HTTPException(404, f"no face {face_id!r}")
        try:
            scene_choices.choose(face_id, choice.scene, choice.shot)
        except PlateError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"could not write {scene_choices.path.name}: {exc}") from exc
        log.info("scene_chosen", face=face_id, scene=choice.scene, shot=choice.shot)
        return {"face": face_id, "scene": choice.scene, "shot": choice.shot}

    # ---- rest sets: the baseline expression each face holds at rest, kept in the assets' expressions.json --

    @app.get("/expressions", **gives(replies.RestSets))
    def expression_list() -> dict:
        return {
            "sets": {n: s.model_dump() for n, s in expressions.sets().items()},
            "builtin": sorted(EXPRESSION_BUILTIN),
            "faces": expressions.choices(),
            "default": DEFAULT_SET,
            "problems": expressions.problems(),
        }

    @app.put("/expressions/faces/{face_id}", **gives(replies.RestChosen))
    def expression_choose(face_id: str, choice: RestChoice) -> dict:
        """Which rest set a face shows. Screens pick it up when they next load the face."""
        if not is_face_id(face_id):
            raise HTTPException(404, f"no face {face_id!r}")
        try:
            expressions.choose(face_id, choice.set)
        except ExpressionError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"could not write {expressions.path.name}: {exc}") from exc
        log.info("rest_chosen", face=face_id, set=choice.set)
        return {"face": face_id, "set": choice.set or DEFAULT_SET}

    @app.put("/expressions/sets/{name}", **gives(RestSet))
    def expression_define(body: RestDefine, name: str = InPath(..., pattern=FACE_ID_PATTERN)) -> dict:
        try:
            rest = check_set(name, body.weights, body.life)
            expressions.define(rest)
        except ExpressionError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"could not write {expressions.path.name}: {exc}") from exc
        log.info("rest_set_defined", set=name)
        return rest.model_dump()

    @app.delete("/expressions/sets/{name}", **gives(replies.Removed))
    def expression_remove(name: str = InPath(..., pattern=FACE_ID_PATTERN)) -> dict:
        if not expressions.remove(name):
            raise HTTPException(404, f"no rest set {name!r} of your own (built-in sets cannot be removed)")
        log.info("rest_set_removed", set=name)
        return {"removed": name}

    # ---- aliases: stable names for faces (a persona's "holly"), kept in the assets' aliases.json -------

    @app.get("/aliases", **gives(replies.Aliases))
    def alias_list() -> dict:
        return {"aliases": aliases.all(), "problems": aliases.problems()}

    @app.put("/aliases/{name}", **gives(replies.AliasSet))
    def alias_set(name: str, target: AliasTarget) -> dict:
        """Make an alias, or point it at another face. Screens watching it load the new face on its next stream."""
        try:
            aliases.set(name, target.face)
        except AliasError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"could not write {aliases.path.name}: {exc}") from exc
        log.info("alias_set", alias=name, face=target.face)
        return {"alias": name, "face": target.face}

    @app.delete("/aliases/{name}", **gives(replies.Removed))
    def alias_remove(name: str) -> dict:
        if not is_face_id(name) or not aliases.remove(name):
            raise HTTPException(404, f"no alias {name!r}")
        log.info("alias_removed", alias=name)
        return {"removed": name}

    # ---- from the editor to a screen ------------------------------------------------------------

    async def on_server(face_id: str) -> dict:
        """What the server says about a face: is it up, does it list the face, which screens watch it."""
        status, health, why = await asyncio.to_thread(server_get, ed.server_url, "/health")
        up = status == 200 and isinstance(health, dict)
        out = {
            "server": ed.server_url,
            "viewer": ed.viewer,
            "server_ok": up,
            "reason": why if why or up else f"{ed.server_url}/health is not an argus-mask server's",
            "read_only": bool(up and health.get("read_only")),
            "listed": False,
            "screens": [],
        }
        if up:
            out["screens"] = (health.get("screens") or {}).get(face_id, [])
            listed, _, _ = await asyncio.to_thread(server_get, ed.server_url, f"/face/{face_id}")
            out["listed"] = listed == 200
        return out

    @app.get("/screen/{face_id}", **gives(replies.ScreenState))
    async def screen(face_id: str) -> dict:
        if not is_face_id(face_id):
            raise HTTPException(404, f"{face_id!r} is not a face id")
        target = aliases.resolve(face_id)
        try:
            store.load(target)
            exported = True
        except FaceError:
            exported = False
        out = await on_server(face_id) | {"face": face_id, "exported": exported}
        if target != face_id:
            out["alias_of"] = target
        if not exported:
            out["hint"] = "Only an exported face can go on a screen: Export it first. A preview is never served."
        elif not out["server_ok"]:
            out["hint"] = f"{out['reason']}, serving the editor's assets directory ({cfg.assets_dir})"
        elif not out["listed"]:
            # The usual cause: the editor and the server were started on different assets directories.
            out["hint"] = (
                f"The server at {ed.server_url} does not list {face_id}. Is it serving the same assets directory "
                f"as the editor ({cfg.assets_dir})? Start it with: argus-mask serve --assets-dir {cfg.assets_dir}"
            )
        return out

    @app.get("/screens", **gives(replies.Screens))
    async def screens() -> dict:
        """The server's screens per face, for the saved-faces cards."""
        status, health, why = await asyncio.to_thread(server_get, ed.server_url, "/health")
        if status != 200 or not isinstance(health, dict):
            return {"server_ok": False, "reason": why, "screens": {}}
        return {"server_ok": True, "reason": None, "screens": health.get("screens") or {}}

    @app.post("/screen/{face_id}/test", **gives(replies.ScreenTested))
    async def screen_test(face_id: str) -> dict:
        """A chime through the server's own source socket, as `push` sends one: its read-only and guards apply."""

        state = await screen(face_id)
        if not state["listed"]:
            raise HTTPException(404, state.get("hint") or f"the server does not list {face_id}")
        try:
            done = await client.push(ed.server_url, face_id, chime(), 24000)
        except client.ClientError as exc:
            raise HTTPException(409, str(exc)) from exc  # the server's own reason: read-only, a live source ...
        return {"ok": True, "screens": len(state["screens"]), "frames": done.get("frames")}

    # ---- broadcast: say and push from the page, as from a terminal --------------------------------

    app.state.broadcasts = broadcasts

    async def served(face_id: str) -> None:
        status, _, why = await asyncio.to_thread(server_get, ed.server_url, f"/face/{face_id}")
        if status != 200:
            raise HTTPException(
                404, why if status is None else f"the server at {ed.server_url} does not serve {face_id}"
            )

    @app.get("/broadcast/state", **gives(replies.BroadcastState))
    async def broadcast_state() -> dict:
        """The server's faces and who is watching them, the TTS defaults, and what is broadcasting from here."""
        status, health, why = await asyncio.to_thread(server_get, ed.server_url, "/health")
        out = {
            "server": ed.server_url,
            "server_ok": status == 200,
            "reason": why,
            "tts_url": cfg.tts_url,
            "tts_voice": cfg.tts_voice,
            "faces": [],
            "jobs": [j.public() for j in broadcasts.jobs.values() if j.state == "running"],
            "record": {"ok": (why_not := recording_ready()) is None, "reason": why_not, "dir": str(ed.recordings_dir)},
        }
        if status == 200 and isinstance(health, dict):
            _, faces, _ = await asyncio.to_thread(server_get, ed.server_url, "/faces")
            rows = [face_row(f) for f in (faces or []) if isinstance(f, dict) and f.get("id")]
            starred = favourites.all()
            rows = sorted(({**r, "favourite": r["id"] in starred} for r in rows), key=lambda r: not r["favourite"])
            cleared = {r["id"]: r["cleared"] for r in rows}  # an alias is as cleared as the face it names
            looks = {r["id"]: r["look"] for r in rows}  # and looks like it
            out |= {
                "read_only": bool(health.get("read_only")),
                "driver": health.get("driver") or {},
                "live": health.get("live") or [],
                "screens": health.get("screens") or {},
                "faces": rows
                + [
                    {
                        "id": alias,
                        "name": f"{alias} → {face}",
                        "kind": "alias",
                        "face": face,  # the face it names: the page shows that face's still
                        "cleared": cleared.get(face, False),  # a face not listed is not known to be cleared
                        "look": looks.get(face),
                    }
                    for alias, face in (health.get("aliases") or {}).items()
                ],
            }
        return out

    def chosen_tts(request: Request, given: str) -> str:
        """The TTS service a request names, or the configured one. A host the caller names is reached from here,
        so that takes the origin check the writes have: no other site may use the editor to probe the LAN.

        A browser sends a GET with no Origin, and over plain HTTP no Sec-Fetch-Site either, so a GET that shows
        neither must carry ``X-Argus-Mask``: another site cannot set a header without a preflight it would fail."""
        given = given.strip()
        if given and given not in cfg.voice_services:
            why = origin_refusal(request.scope, request.headers)
            named = request.headers.get("origin") in ed.ui_origins  # our own UI, on another origin
            if why is None and not named and request.headers.get("sec-fetch-site") == "cross-site":
                why = "a cross-site request may not name a TTS service"
            unmarked = "origin" not in request.headers and "x-argus-mask" not in request.headers
            ours = request.headers.get("sec-fetch-site") in ("same-origin", "none")
            if why is None and unmarked and not ours and request.method in ("GET", "HEAD"):
                why = (
                    "cannot tell this request is not from another site, so it may not name a TTS service: "
                    "reload the editor page, or from a script send the header X-Argus-Mask: 1"
                )
            if why is not None:
                raise HTTPException(403, why)
        return given or cfg.tts_url

    # -- the Voices page --------------------------------------------------------------------------------

    @app.get("/voice/state", **gives(replies.VoiceState))
    def voice_state() -> dict:
        base = client.http_base(cfg.tts_url)
        return {
            "tts_url": cfg.tts_url,
            "can_make": base is not None,
            "reason": None
            if base is not None
            else "making a voice needs an HTTP TTS service with the /synthesise contract (Miso); set ARGUS_MASK_TTS_URL",
            "voices": voice_store.records(),
            "outstanding": retractions.listing(),  # revoked, and not yet confirmed deleted from their TTS service
            "retries": not cfg.read_only,
            "sources": list(SOURCES),
            "deliveries": list(DELIVERIES),
        }

    @app.post("/voice/check", **takes("audio/wav"), **gives(replies.CheckedClip))
    async def voice_check(
        request: Request,
        name: str = Query("clip.wav", max_length=200),
        transcript: str = Query("", max_length=3000),
    ) -> dict:
        """A clip (the body, a WAV file) checked as a reference for a voice, and kept by its hash for making one."""
        data = await read_body(request)  # up to the cap, never the whole of whatever is sent
        try:
            samples, rate = await asyncio.to_thread(wav_from_bytes, data, name)
        except AudioError as exc:
            raise HTTPException(422, str(exc)) from exc
        report = await asyncio.to_thread(analyse, samples, rate, transcript)
        sha = await asyncio.to_thread(voice_store.stage, data)
        return {"sha": sha, "name": name, "report": report.public()}

    @app.get("/voice/clip/{sha}", **sends("audio/wav"))
    def voice_clip(sha: str) -> FileResponse:
        try:
            return FileResponse(voice_store.clip(sha), media_type="audio/wav")
        except VoiceError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/voice/assess", **gives(replies.VoiceReport))
    def voice_assess(clips: Annotated[list[dict], Body(json_schema_extra={"items": _REPORT_SCHEMA})]) -> dict:
        """The set of checked clips (their reports, as /voice/check gave them): enough speech, and one voice."""
        try:
            return assess(clips[:5]).public()
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise HTTPException(422, "send the reports /voice/check gave") from exc

    @app.post("/voice/generate", **gives(replies.Generation))
    async def voice_generate(req: VoiceGenerate, request: Request) -> dict:
        tts = chosen_tts(request, req.tts_url)
        if not tts.startswith(("http://", "https://", "wyoming://")):
            raise HTTPException(422, "a TTS service is needed: set ARGUS_MASK_TTS_URL")
        body: dict = {"text": req.script}
        if req.description.strip():
            body["voice_description"] = req.description.strip()
        else:
            # A speaker that is not one of the service's own is a stored clone (client.voiced puts it on
            # voice_clone_id). The same consent check as /voice/try, before any audio is asked for.
            speaker = req.speaker.strip() or "0"
            if why := voice_refusal(ed.voices_dir, consents, speaker, use="speech", at=store.clock()):
                raise HTTPException(403, why)
            body = client.voiced(body, speaker, tts)
        if req.instruction.strip():
            body["instruction"] = req.instruction.strip()
        if req.temperature is not None:
            body["temperature"] = req.temperature
        try:
            job = generations.start(tts, body)
        except VoiceError as exc:
            raise HTTPException(409, str(exc)) from exc
        log.info("voice_generate", chars=len(req.script))  # never the script
        return job.public()

    @app.get("/voice/generate/{job_id}", **gives(replies.Generation))
    def voice_generation(job_id: str) -> dict:
        job = generations.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "no such candidate")
        return job.public()

    @app.post("/voice/create", **gives(replies.VoiceRecord))
    async def voice_create(req: VoiceCreate, request: Request) -> dict:
        """Make a voice on the TTS service from checked clips, and keep its record: where it came from, and the clips."""
        async with making:
            return await make_voice(req, request)

    async def make_voice(req: VoiceCreate, request: Request) -> dict:
        tts = chosen_tts(request, req.tts_url)
        if client.http_base(tts) is None:
            raise HTTPException(422, "making a voice needs an HTTP TTS service with the /synthesise contract (Miso)")
        try:
            source = provenance(req.source)
            paths = [voice_store.clip(c.sha) for c in req.clips]
        except VoiceError as exc:
            raise HTTPException(422, str(exc)) from exc
        if source["kind"] == "consented":
            # The record decides whether the voice may be made, and in which deliveries (argus-mask#26).
            found = consents.check_voice(source, delivery=req.delivery, use=None, at=store.clock())
            if (why := refusal(found)) is not None:
                raise HTTPException(403, f"this voice may not be made: {why}")
        if voice_store.record(req.id) is not None:
            raise HTTPException(409, f"there is already a voice called {req.id}: delete it first, or pick another name")
        try:
            health = await asyncio.to_thread(client.tts_health, tts, wait=True)
        except client.ClientError as exc:  # still loading its model
            raise HTTPException(502, str(exc)) from exc
        if health is None:
            # No answer is not "local": a hosted engine whose /health is failing may still take the clips.
            base = client.http_base(tts)
            raise HTTPException(
                502,
                f"the TTS service at {base} does not answer {base}/health with its JSON, so whether it is hosted is "
                "not known and no recording was sent to it: check that the service is up and answers /health, then "
                "make the voice again, or pick another TTS service",
            )
        if client.tts_hosted(health):
            # A hosted engine (argus-echo's grok) would send these clips, a real person's voice among them, to a
            # third party, under rules the Voices page does not check (Grok: one clip of 90-120 s, an xAI
            # Enterprise plan, the US only). Mask makes its voices on a local engine.
            engine = client.tts_engine(tts, health) or "this engine"
            raise HTTPException(
                422,
                f"{engine} at {client.http_base(tts)} is hosted: the Voices page does not send recordings to a "
                "third party. Make the voice on a local engine (pick argus-echo's XTTS, the suite's cloning engine, "
                "as the TTS service; ARGUS_XTTS_URL), or make it in the provider's own console and pick it from "
                "the voice list.",
            )
        try:
            existing = await asyncio.to_thread(client.tts_voices, tts)
        except client.ClientError as exc:
            raise HTTPException(502, str(exc)) from exc
        if existing and any(v["name"] == f"clone:{req.id}" for v in existing):
            raise HTTPException(409, f"the TTS service already has a voice called {req.id}: pick another name")
        reports = []
        for clip, path in zip(req.clips, paths, strict=True):
            samples, rate = await asyncio.to_thread(read_wav, path)
            reports.append(
                (await asyncio.to_thread(analyse, samples, rate, clip.transcript, generated=clip.generated)).public()
            )
        for clip, report in zip(req.clips, reports, strict=True):
            if report["verdict"] == "not suitable":
                bad = "; ".join(c["label"] for c in report["checks"] if c["verdict"] == "bad")
                raise HTTPException(422, f"{clip.name} is not suitable ({bad}): see its checks")
        overall = assess(reports).public()
        if overall["verdict"] == "not suitable":
            raise HTTPException(422, "; ".join(c["advice"] for c in overall["checks"] if c["verdict"] == "bad"))
        transcript = " ".join(c.transcript.strip() for c in req.clips)
        clips = [(c.name, await asyncio.to_thread(path.read_bytes)) for c, path in zip(req.clips, paths, strict=True)]
        try:
            async with gpu_lease(gpu, VOICE_MAKE, f"argus-mask:voice:{req.id}"):  # the service clones on its GPU
                made = await asyncio.to_thread(client.clone_voice, tts, req.id, req.name, clips, transcript)
        except client.ReplyLost as exc:
            base = client.http_base(tts)
            log.error("voice_maybe_orphaned", voice=req.id, tts=base, reason=str(exc))
            raise HTTPException(
                502,
                f"{exc}. {base} was sent the recordings and may still have made the clone {req.id!r}, which has no "
                "record here, so a consent revocation cannot find it: look for it in that service's voices and delete "
                "it there by hand, then make the voice again",
            ) from exc
        except client.ClientError as exc:
            raise HTTPException(502, str(exc)) from exc
        except (GpuLeaseRefused, GpuLeaseTimeout) as exc:
            raise HTTPException(503, f"no GPU for the voice yet: {exc}") from exc
        if source["kind"] == "consented":
            # The check before the clone misses a revocation that lands while it runs: withdraw only sees a
            # voice.json, and this one is not written yet. Check again, and take the clone off the service if the
            # record no longer allows the voice, so a revoked person's voice does not stay there.
            again = consents.check_voice(source, delivery=req.delivery, use=None, at=store.clock())
            if (why := refusal(again)) is not None:
                companion = made.get("companion_id") if isinstance(made, dict) else None
                clone_id = service_voice_id({"id": req.id, "service": {"companion_id": companion}})
                leftover: BaseException | None = None
                unconfirmed: str | None = None
                try:
                    await asyncio.to_thread(client.delete_voice, tts, clone_id)
                except client.ServiceRefused as exc:
                    leftover = exc
                    if exc.status == 404:  # made a moment ago: gone only if the service's own list says so
                        unconfirmed = await clone_not_gone(tts, clone_id)
                        leftover = exc if unconfirmed else None
                except client.ClientError as exc:
                    leftover = exc
                detail = f"this voice may not be made: {why}"
                if leftover is not None:
                    detail += f"; the clone {clone_id!r} may still be on the service ({unconfirmed or leftover}): "
                    detail += "delete it there"
                raise HTTPException(403, detail) from leftover
        record = {
            "id": req.id,
            "name": req.name,
            "delivery": req.delivery,
            "tts": client.http_base(tts),
            "created": time.time(),
            "source": source,
            "clips": [
                {
                    "file": f"clip-{i + 1}.wav",
                    "name": c.name,
                    "sha256": c.sha,
                    "transcript": c.transcript,
                    "seconds": r["metrics"]["seconds"],
                    "verdict": r["verdict"],
                    **({"generator": c.generator.strip()} if c.generated and c.generator.strip() else {}),
                }  # fmt: skip
                for i, (c, r) in enumerate(zip(req.clips, reports, strict=True))
            ],
            "check": {
                "verdict": overall["verdict"],
                "score": overall["score"],
                "speech_seconds": overall["metrics"]["speech_seconds"],
            },  # noqa: E501
            "service": {
                k: made.get(k) for k in ("companion_id", "voice_clone_id", "total_seconds", "engine") if k in made
            },
        }
        try:
            # The bytes that were sent, not the staged files: those may have been evicted while the service cloned.
            await asyncio.to_thread(voice_store.write, record, [data for _, data in clips])
        except Exception as exc:  # noqa: BLE001 - any failure leaves the clone with no record
            # Without its record nothing here can find the clone again, a revocation least of all: take it back.
            await unmake_voice(tts, record, exc)
        log.info("voice_made", voice=req.id, source=source["kind"], delivery=req.delivery)
        return record

    async def clone_not_gone(tts: str, clone: str) -> str | None:
        """After a service answered 404 to deleting *clone*: None once its own list shows the clone is not there,
        else why that cannot be said. The 404 alone is no proof: it is also the answer for an id the service could
        not match or remove (Miso answers 404 for both), and for a service with no delete route."""
        base = client.http_base(tts)
        try:
            listed = await asyncio.to_thread(client.clone_listed, tts, clone)
        except client.ClientError as exc:
            return f"{base} answered 404 to the delete, and could not then be asked for its clones ({exc})"
        if listed is None:
            return f"{base} answered 404 to the delete and gives no list of its clones to check {clone!r} against"
        if listed:
            return f"{base} answered 404 to the delete but still lists {clone!r}"
        return None

    async def unmake_voice(tts: str, record: dict, failed: Exception) -> NoReturn:
        """Delete a clone whose record could not be written from its service, and answer with what is left to do."""
        clone, base = service_voice_id(record), client.http_base(tts)
        why = f"the voice's record could not be saved in {ed.voices_dir} ({type(failed).__name__}: {failed})"
        try:
            await asyncio.to_thread(client.delete_voice, tts, clone)
        except Exception as exc:  # noqa: BLE001 - whatever stopped the delete, the person must hear of the clone
            # A 404 too: the clone was made a moment ago, so it is no delete route, or an id the service could not
            # match or remove (Miso answers 404 for both), not a clone that is gone.
            log.error("voice_orphaned", voice=record["id"], clone=clone, tts=base, reason=str(exc))
            raise HTTPException(
                500,
                f"{why}, and its clone {clone!r} could not be deleted from {base} ({exc}): delete {clone!r} on "
                "that service by hand, since nothing here (a consent revocation included) can find it, then free "
                "space or fix the folder's permissions and make the voice again",
            ) from failed
        log.warning("voice_unmade", voice=record["id"], clone=clone, tts=base, reason=str(failed))
        raise HTTPException(
            500,
            f"{why}, so its clone was deleted from {base} and no voice was made: free space or fix the folder's "
            "permissions, then make the voice again",
        ) from failed

    @app.post("/voice/try", **sends("audio/wav"))
    async def voice_try(req: VoiceTry, request: Request) -> Response:
        """A line in a voice, as a WAV for the browser to play: no face involved."""
        tts = chosen_tts(request, req.tts_url)
        if not tts.startswith(("http://", "https://", "wyoming://")):
            raise HTTPException(422, "a TTS service is needed: set ARGUS_MASK_TTS_URL")
        if why := voice_refusal(ed.voices_dir, consents, req.voice, use="speech", at=store.clock()):
            raise HTTPException(403, why)
        body = client.voiced(
            {"text": req.text, **({"temperature": req.temperature} if req.temperature else {})}, req.voice, tts
        )
        try:
            pcm, fmt, _ = await client.synthesise(tts, body, tidy=req.tidy)
        except client.ClientError as exc:
            raise HTTPException(502, str(exc)) from exc
        from argus_mask.editor.voices import pcm_to_float  # noqa: PLC0415

        return Response(wav_bytes(pcm_to_float(pcm, fmt), fmt.sample_rate), media_type="audio/wav")

    @app.delete("/voice/{voice_id}", **gives(replies.VoiceDeleted))
    async def voice_delete(voice_id: str, request: Request, tts_url: str = Query("", max_length=500)) -> dict:
        """Remove a voice made here: from the TTS service, and its record to the trash. Only voices with a record."""
        record = voice_store.record(voice_id)
        if record is None:
            raise HTTPException(404, "only a voice made on this page (one with a record here) can be deleted here")
        # The clone is on the service the voice was made on, whatever the caller names: the record is trashed only
        # once that service has said it is gone, or when there is no service to ask. The record is the only way from
        # here to the clone (a consent revocation finds it by the record), so a 404 alone does not trash it.
        made_on = record.get("tts")
        tts = f"{made_on}/synthesise" if isinstance(made_on, str) and made_on else chosen_tts(request, tts_url)
        removed = False
        if client.http_base(tts) is not None:
            try:
                await asyncio.to_thread(client.delete_voice, tts, service_voice_id(record))
                removed = True
            except client.ServiceRefused as exc:
                if exc.status != 404:
                    raise HTTPException(502, str(exc)) from exc
                clone = service_voice_id(record)
                if (why := await clone_not_gone(tts, clone)) is not None:
                    raise HTTPException(
                        502,
                        f"{why}, so the voice is kept: check on that service whether the clone {clone!r} is there, "
                        f"delete it there if it is, then delete the voice here again; if the service cannot say, "
                        f"remove {ed.voices_dir / voice_id} by hand once the clone is gone",
                    ) from exc
                # gone already, by the list of the service that had it: the record goes
            except client.ClientError as exc:
                raise HTTPException(502, str(exc)) from exc
        elif tts.strip():
            raise HTTPException(
                409,
                f"the voice's clone is on {tts}, which this page cannot delete from (it is not an HTTP service): "
                "delete it there, then remove the voice's folder from the voices directory by hand",
            )
        voice_store.trash(voice_id)
        return {"id": voice_id, "removed_from_tts": removed}

    @app.get("/voices", **gives(replies.Voices))
    async def voices(request: Request, tts: str = Query("", max_length=500)) -> dict:
        """The voices the TTS service offers, if it says (a Wyoming server does; the HTTP contract cannot).

        A host the caller names is reached from here, so a read though it is, that takes the origin check
        the writes have: no other site may use the editor to probe the LAN.
        """
        tts = chosen_tts(request, tts)
        if not tts:
            return {"tts_url": tts, "listed": False, "voices": [], "reason": "no TTS service set"}
        try:
            found = await asyncio.to_thread(client.tts_voices, tts)
        except client.ClientError as exc:
            return {"tts_url": tts, "listed": False, "voices": [], "reason": str(exc)}
        if found is None:
            return {"tts_url": tts, "listed": False, "voices": [], "reason": "this service does not list its voices"}
        return {"tts_url": tts, "listed": True, "voices": found}

    @app.get("/voices/all", **gives(replies.VoiceServices))
    async def voices_all() -> dict:
        """The voices of every configured TTS service (``ARGUS_MASK_TTS_URL`` first, then ``ARGUS_MASK_TTS_SERVICES``
        and the suite's XTTS), asked at once. Only configured services, so no caller names a host here."""

        async def one(tts: str) -> dict:
            found, reason, health = None, None, None
            try:
                found, health = await asyncio.gather(
                    asyncio.to_thread(client.tts_voices, tts), asyncio.to_thread(client.tts_health, tts)
                )
            except client.ClientError as exc:
                reason = str(exc)
            engine = client.tts_engine(tts, health) if health is not None else None
            if found is None and reason is None:
                reason = "this service does not list its voices"
            elif found == [] and reason is None:  # XTTS answers its list with an error while its model loads
                reason = "no voices listed yet: it may still be loading"
            return {
                "tts_url": tts,
                "engine": engine,
                "default": tts == cfg.tts_url,
                "hosted": client.tts_hosted(health),  # billed by its provider, and what it says leaves the network
                "listed": found is not None,
                "voices": found or [],
                "reason": reason,
            }

        return {"services": list(await asyncio.gather(*(one(t) for t in cfg.voice_services)))}

    @app.post("/broadcast/say", **gives(replies.Broadcast))
    async def broadcast_say(req: Say, request: Request) -> dict:
        tts_url = chosen_tts(request, req.tts_url).strip()
        if not tts_url.startswith(("http://", "https://", "wyoming://")):
            raise HTTPException(422, "a TTS service is needed: an http(s):// or wyoming:// URL (or ARGUS_MASK_TTS_URL)")
        await served(req.face)
        spoken = voice_of(req.params, req.voice or cfg.tts_voice, wyoming=tts_url.startswith("wyoming://"))
        for use in ("avatar", "video") if req.record is not None else ("avatar",):
            if why := voice_refusal(ed.voices_dir, consents, spoken, use=use, at=store.clock()):  # type: ignore[arg-type]
                raise HTTPException(403, why)
        body = client.voiced({**req.params, "text": req.text}, req.voice or cfg.tts_voice, tts_url)
        if req.record is not None and (why_not := recording_ready()) is not None:
            raise HTTPException(422, why_not)
        try:
            job = broadcasts.say(
                req.face,
                tts_url,
                body,
                seed=req.seed,
                stream=req.stream,
                pause_ms=req.pause,
                tidy=req.tidy,
                context=req.context,
                disclose=voice_disclosed(ed.voices_dir, spoken),
                record=req.record.options() if req.record else None,
            )
        except Broadcasting as exc:
            raise HTTPException(409, str(exc)) from exc
        log.info("broadcast", face=req.face, kind="say", chars=len(req.text))  # never the text itself
        return job.public()

    @app.post("/broadcast/push", **takes("audio/wav"), **gives(replies.Broadcast))
    async def broadcast_push(
        request: Request,
        face: str = Query(..., pattern=FACE_ID_PATTERN),
        seed: int = Query(0, ge=0, le=2**31 - 1),
        name: str = Query("audio.wav", max_length=200),
        record: bool = Query(False, description="also record the broadcast to a file"),
        record_size: RecordSize = Query("1280x720"),
        record_quality: RecordQuality = Query("high"),
    ) -> dict:
        """An audio file (WAV) for a face, as `argus-mask push` plays one: the request's body is the file."""
        if record and (why_not := recording_ready()) is not None:
            raise HTTPException(422, why_not)
        data = await read_body(request)  # up to the cap, never the whole of whatever is sent
        await served(face)
        try:
            mono, rate = await asyncio.to_thread(wav_from_bytes, data, name)
        except AudioError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            job = broadcasts.push(
                face,
                mono,
                rate,
                seed=seed,
                name=name,
                record=Record(size=record_size, quality=record_quality).options() if record else None,
            )
        except Broadcasting as exc:
            raise HTTPException(409, str(exc)) from exc
        log.info("broadcast", face=face, kind="push", seconds=round(len(mono) / rate, 2))
        return job.public()

    @app.get("/recordings", **gives(list[replies.Recording]))
    def recordings() -> list[dict]:
        """The clips recorded here, newest first."""
        root = ed.recordings_dir
        if not root.is_dir():
            return []
        clips = []
        # nosemgrep: handler-scans-all - the response is every recording; an index would not shrink it
        for p in root.iterdir():
            if p.suffix in (".mp4", ".webm") and is_safe_name(p.name, _RECORDING, max_len=_RECORDING_MAX):
                with contextlib.suppress(OSError):  # gone, or not a file, between the listing and the look
                    if p.is_file():
                        clips.append((p.name, p.stat()))
        clips.sort(key=lambda c: c[1].st_mtime, reverse=True)
        return [{"name": name, "bytes": st.st_size, "modified": st.st_mtime} for name, st in clips]

    @app.get("/recordings/{name}", **sends(*_RECORDING_TYPES.values()))
    def recording(name: str) -> FileResponse:
        """One recorded file: a plain name in the recordings directory, nothing else."""
        if not is_safe_name(name, _RECORDING, max_len=_RECORDING_MAX):  # before the name is joined to anything
            raise HTTPException(404, "no such recording")
        path = ed.recordings_dir / name
        # nosemgrep: request-path-to-fs - is_safe_name refused anything but a plain recording name above
        if not path.is_file() or path.resolve().parent != ed.recordings_dir.resolve():
            raise HTTPException(404, "no such recording")
        return FileResponse(path, filename=name, media_type=_RECORDING_TYPES[path.suffix])

    @app.get("/broadcast/{job_id}", **gives(replies.Broadcast))
    def broadcast_job(job_id: str) -> dict:
        job = broadcasts.get(job_id)
        if job is None:
            raise HTTPException(404, "no such broadcast")
        return job.public()

    @app.post("/broadcast/{job_id}/stop", **gives(replies.Stopping))
    def broadcast_stop(job_id: str) -> dict:
        if not broadcasts.stop(job_id):
            raise HTTPException(404, "no such broadcast running")
        return {"stopping": job_id}

    # The viewer's own modules, scenes and vendored libraries: one copy in the package, for these pages and for a UI
    # served elsewhere (viewer/modules.json lists what such a UI may import; docs/editor-ui.md).
    app.mount("/viewer", StaticFiles(directory=VIEWER_DIR), name="viewer")
    if ed.pages:
        app.mount("/", StaticFiles(directory=PAGE_DIR, html=True), name="page")
    return app
