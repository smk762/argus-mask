"""What the editor's routes answer with, as models: the response half of the published API (``editor/api.py``, #376).

The routes build plain dicts; these say what is in them. A field missing here still reaches the client (``extra`` is
allowed, so an answer is never cut down to its model), but the tests turn on :attr:`Reply.strict`, under which an
unlisted field fails: the contract cannot fall behind the routes unnoticed. A client ignores fields it does not know,
as a new minor version may add some.

:class:`Passed` is for what another service said (a TTS service's voices, darkroom's records, the server's
``/health``): the fields mask's pages read are named, and the rest is that service's own.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, model_validator

from argus_mask.editor.guided import Check, Standing, StepFields
from argus_mask.editor.preset import Preset
from argus_mask.models import FaceManifest, RestSet


class Reply(BaseModel):
    """An answer of the editor's own."""

    model_config = ConfigDict(extra="allow")
    strict: ClassVar[bool] = False  # the tests set it (tests/conftest.py)

    @model_validator(mode="after")
    def _all_listed(self) -> Reply:
        if type(self).strict and self.model_extra:
            raise ValueError(f"{type(self).__name__} does not list {sorted(self.model_extra)}: add them (replies.py)")
        return self


class Passed(BaseModel):
    """What another service said, passed on: it may hold fields that are not listed here."""

    model_config = ConfigDict(extra="allow")


def gives(model: Any) -> dict[str, Any]:  # noqa: ANN401 - a model, or a list or dict of them
    """Route options for an answer shaped as *model*. A key the route left out stays out, not null."""
    return {"response_model": model, "response_model_exclude_unset": True}


class Removed(Reply):
    removed: str


# ---- the library, packs and presets ------------------------------------------------------------------


class Asset(Reply):
    part: str
    name: str
    ref: str = Field(description="how a preset names it")
    license: str
    author: str
    slot: str | None = Field(None, description="clothes only: where on the body it is worn")
    warning: str | None = None


class PackAsset(Passed):
    """One asset of a pack, as the catalogue lists it."""

    name: str
    type: str | None = None
    author: str | None = None
    license: str | None = None
    thumb: str | None = None


class Pack(Reply):
    id: str
    description: str
    license: str
    bytes: int | None
    page: str
    installed: bool
    installable: bool
    reason: str | None = Field(description="why it cannot be installed")
    assets: list[PackAsset]


class PackInstall(Reply):
    id: str
    pack: str
    state: Literal["downloading", "unpacking", "done", "failed", "stopped"]
    done_bytes: int
    total_bytes: int | None
    error: str | None
    result: dict[str, JsonValue] | None
    seconds: float


class Packs(Reply):
    data_dir: str | None
    ready: bool
    packs: list[Pack]
    jobs: list[PackInstall]


class Modifier(Reply):
    name: str
    group: str
    label: str
    min: float
    ends: list[str]


class Modifiers(Reply):
    groups: dict[str, str]
    modifiers: list[Modifier]


class PresetRow(Reply):
    preset: Preset
    exported: bool
    previewed: bool


class Built(Reply):
    manifest: FaceManifest
    seconds: float
    triangles: int | None
    bytes: int | None
    age_years: float
    key: str = Field(description="names the build for GET /cache/{key}")
    cached: bool


class Exported(Reply):
    manifest: FaceManifest
    path: str


# ---- saved faces --------------------------------------------------------------------------------------


class SavedCopy(Reply):
    name: str
    kind: str
    cleared: bool
    license: str
    notes: str
    editable: bool
    updated: float = Field(description="seconds since 1970")
    bytes: int
    sha256: str


class SavedFace(Reply):
    id: str
    export: SavedCopy | None
    preview: SavedCopy | None
    refused: str | None = Field(None, description="why the server does not serve the export")


class Renamed(Reply):
    id: str


class Deleted(Reply):
    trash: str


# ---- guided faces -------------------------------------------------------------------------------------


class _StepJob(Reply):
    id: str
    build: str
    state: Literal["queued", "running", "done", "failed", "stopped"]
    stage: str
    error: str | None
    status: Standing | None = Field(default=None, description="how its result stands, once it has one")
    seconds: float


class SourceJob(_StepJob):
    step: Literal["source"]
    kind: Literal["generate", "restyle"]
    candidate: str | None
    candidates: list[str]


class Ranked(Reply):
    candidate: str
    status: Standing
    score: float
    reasons: str


class RankedChecks(Ranked):
    checks: list[Check]


class PortraitJob(_StepJob):
    step: Literal["portrait"]
    candidates: list[str]
    ranking: list[Ranked]


class BuildJob(_StepJob):
    step: Literal["build"]
    candidate: str
    fit_shape: bool
    cached: bool


class LikenessJob(_StepJob):
    step: Literal["likeness"]
    candidate: str


class RestJob(_StepJob):
    step: Literal["rest"]
    candidate: str


class TurnsJob(_StepJob):
    step: Literal["turns"]
    candidate: str
    limits: dict[str, float | None] | None


class SpeechJob(_StepJob):
    step: Literal["speech"]
    candidate: str
    scores: dict[str, float] | None


class AgeJob(_StepJob):
    step: Literal["age"]
    candidate: str
    scores: dict[str, float] | None


GuidedJob = Annotated[
    SourceJob | PortraitJob | BuildJob | LikenessJob | RestJob | TurnsJob | SpeechJob | AgeJob,
    Field(discriminator="step"),
]


class _Ready(Reply):
    ready: bool
    reason: str | None = Field(description="why the step cannot run here")


class SourceState(_Ready):
    darkroom: str
    styles: list[str]
    jobs: list[SourceJob]


class PortraitState(_Ready):
    curator: str | None
    ocr: str | None
    landmarker: bool
    jobs: list[PortraitJob]


class PortraitRanking(PortraitState):
    ranking: list[RankedChecks]


class BuildState(_Ready):
    jobs: list[BuildJob]


class LikenessState(_Ready):
    dinov2: bool
    jobs: list[LikenessJob]


class RestState(_Ready):
    jobs: list[RestJob]


class TurnsState(_Ready):
    jobs: list[TurnsJob]


class SpeechState(_Ready):
    reference: str
    jobs: list[SpeechJob]


class AgeState(_Ready):
    older_years: float
    jobs: list[AgeJob]


class GuidedStep(Reply):
    name: str
    per: Literal["candidate", "pick", "face"]
    needs: list[str]
    about: str


class GuidedSummary(Reply):
    id: str
    name: str
    created: AwareDatetime
    updated: AwareDatetime
    candidates: list[str]
    picked: str | None
    face: dict[str, Standing]


class GuidedList(Reply):
    builds: list[GuidedSummary]
    refused: dict[str, str] = Field(description="each build that could not be read, and why")
    steps: list[GuidedStep]
    source: SourceState
    portrait: PortraitState
    lam: BuildState
    likeness: LikenessState
    rest: RestState
    turns: TurnsState
    speech: SpeechState
    age: AgeState
    styles: list[str]


class ResultView(StepFields):
    """A step's result, with where it stands."""

    status: Standing
    digest: str


class StepState(Reply):
    status: Standing
    blockers: list[str]


class PickState(Reply):
    status: Standing
    candidate: str | None


class CandidateState(Reply):
    steps: dict[str, StepState]
    pick: list[str] = Field(description="what stands in the way of picking it")


class FaceState(Reply):
    pick: PickState
    scene: StepState
    save: StepState


class GuidedView(Reply):
    """A guided build's record (``build.json``), with what is derived from it."""

    record_version: str
    id: str
    name: str
    created: AwareDatetime
    updated: AwareDatetime
    results: list[ResultView]
    candidates: dict[str, CandidateState]
    picked: str | None
    face: FaceState


class DarkroomRecord(Passed):
    """One of argus-darkroom's generation records."""


class DarkroomRecords(Passed):
    records: list[DarkroomRecord] = Field(default_factory=list)
    total: int | None = None
    page: int | None = None
    page_size: int | None = None


# ---- backdrops, rest sets, aliases -------------------------------------------------------------------


class SceneChosen(Reply):
    face: str
    scene: str | None
    shot: str | None


class RestSets(Reply):
    sets: dict[str, RestSet]
    builtin: list[str]
    faces: dict[str, str]
    default: str
    problems: dict[str, str]


class RestChosen(Reply):
    face: str
    set: str


class Aliases(Reply):
    aliases: dict[str, str]
    problems: dict[str, str]


class AliasSet(Reply):
    alias: str
    face: str


# ---- screens and broadcasts --------------------------------------------------------------------------


class Screen(Passed):
    """A screen, as the server's ``/health`` lists it."""

    display: str | None = None
    audio_ready: bool | None = None
    kiosk: bool | None = None
    sound: str | None = None


class ScreenState(Reply):
    server: str
    viewer: str
    server_ok: bool
    reason: str | None
    read_only: bool
    listed: bool
    screens: list[Screen]
    face: str
    exported: bool
    alias_of: str | None = None
    hint: str | None = None


class Screens(Reply):
    server_ok: bool
    reason: str | None
    screens: dict[str, list[Screen]]


class ScreenTested(Reply):
    ok: bool
    screens: int
    frames: int | None


class BroadcastEvent(Reply):
    at: float
    kind: str
    text: str


class BroadcastResult(Passed):
    """How the server says the audio went."""

    frames: int | None = None
    duration_ms: float | None = None


class Broadcast(Reply):
    id: str
    face: str
    kind: Literal["say", "push"]
    summary: str
    state: Literal["running", "done", "failed", "stopped"]
    events: list[BroadcastEvent]
    result: BroadcastResult | None
    files: list[str]
    seconds: float


class BroadcastFace(Reply):
    id: str
    name: str
    kind: str | None
    cleared: bool
    look: str | None = Field(description="changes whenever the face's picture would")
    favourite: bool | None = None
    face: str | None = Field(None, description="an alias: the face it names")


class Recorder(Reply):
    ok: bool
    reason: str | None
    dir: str


class Driver(Passed):
    """The server's driver, as its ``/health`` describes it."""

    name: str | None = None
    model: str | None = None
    available: bool | None = None
    reason: str | None = None


class BroadcastState(Reply):
    """``read_only``, ``driver``, ``live`` and ``screens`` are the server's: absent while it does not answer."""

    server: str
    server_ok: bool
    reason: str | None
    tts_url: str
    tts_voice: str
    faces: list[BroadcastFace]
    jobs: list[Broadcast]
    record: Recorder
    read_only: bool | None = None
    driver: Driver | None = None
    live: list[str] | None = None
    screens: dict[str, list[Screen]] | None = None


class Stopping(Reply):
    stopping: str


class Recording(Reply):
    name: str
    bytes: int
    modified: float = Field(description="seconds since 1970")


# ---- voices ------------------------------------------------------------------------------------------


class VoiceCheck(Reply):
    id: str
    label: str
    value: str
    verdict: Literal["good", "warn", "bad", "info"]
    advice: str


class VoiceReport(Reply):
    score: int
    verdict: Literal["good", "usable", "not suitable"]
    metrics: dict[str, JsonValue]
    checks: list[VoiceCheck]


class CheckedClip(Reply):
    sha: str = Field(description="names the clip for GET /voice/clip/{sha} and POST /voice/create")
    name: str
    report: VoiceReport


class Candidate(Reply):
    sha: str
    transcript: str
    report: VoiceReport


class Generation(Reply):
    id: str
    state: Literal["running", "done", "failed", "stopped"]
    error: str | None
    result: Candidate | None
    seconds: float


class VoiceRecord(Passed):
    """A voice's ``voice.json``. Read from disk as it is, so one written by an older version may lack fields."""

    id: str
    name: str | None = None
    delivery: str | None = None
    tts: str | None = None
    created: float | None = Field(None, description="seconds since 1970")
    source: dict[str, JsonValue] | None = None
    clips: list[dict[str, JsonValue]] | None = None
    check: dict[str, JsonValue] | None = None
    service: dict[str, JsonValue] | None = None


class OutstandingVoice(Reply):
    """A revoked voice its TTS service has not yet confirmed deleting."""

    id: str
    tts: str | None
    reason: str | None


class VoiceState(Reply):
    tts_url: str
    can_make: bool
    reason: str | None
    voices: list[VoiceRecord]
    outstanding: list[OutstandingVoice]
    retries: bool
    sources: list[str]
    deliveries: list[str]


class VoiceDeleted(Reply):
    id: str
    removed_from_tts: bool


class OfferedVoice(Passed):
    """A voice a TTS service offers, as it describes it."""

    name: str
    description: str | None = None
    languages: list[str] | None = None
    speakers: list[str] | None = None


class Voices(Reply):
    tts_url: str
    listed: bool
    voices: list[OfferedVoice]
    reason: str | None = None


class VoiceService(Voices):
    engine: str | None
    default: bool
    hosted: bool = Field(description="billed by its provider, and what it says leaves the network")


class VoiceServices(Reply):
    services: list[VoiceService]
