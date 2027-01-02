"""Settings, read from the variables ``argus_mask.declared`` lists."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from argus_cortex.settings import Setting

from argus_mask import declared
from argus_mask.drivers import DRIVERS

DEFAULT_PORT = 8109
DEFAULT_EDITOR_PORT = 8111  # 8110 is argus-realms, 8112 the Audio2Face server
DEFAULT_FPS = 30
DEFAULT_DARKROOM_URL = "http://localhost:8106"


class ConfigError(ValueError):
    """A setting that cannot be used."""


def _env(setting: Setting) -> str:
    """The setting's value, its declared default when unset or blank, or "" when it has none."""
    return setting.get() or ""


def _peer(peer: str, own: Setting | None, default: str | None = None) -> str:
    """Another service's base URL: *own*, then the suite-wide ``ARGUS_<PEER>_URL``, then *default* (cortex's
    ``peers``, which also reads the suite file). Empty when nothing names it, or ``off`` turns it off.
    A value that is not an http(s) URL is a :class:`ConfigError` naming the variable, never read as unset."""
    from argus_cortex.peers import PeerRefused, peer_url  # noqa: PLC0415

    try:
        return peer_url(peer, *([own.name] if own else []), default=default) or ""
    except PeerRefused as exc:
        raise ConfigError(str(exc)) from None


# The echo engine mask falls back to when ARGUS_MASK_TTS_URL is unset: XTTS-v2, the suite's cloning engine.
TTS_PEER = "xtts"
# Echo engines whose voices the editor also offers when the suite names them (ARGUS_<PEER>_URL): Grok Voice, hosted
# by xAI (argus-echo#67). Never a default: every character it says is billed to the operator's xAI key.
TTS_EXTRA_PEERS = ("grok",)
TTS_STREAM_PATH = "/synthesise/stream"


def _tts_url() -> str:
    """The TTS stream endpoint. ``ARGUS_MASK_TTS_URL`` is used as written (a stream endpoint with its path, or
    ``wyoming://host:port``, so it is not a peer's base URL); ``off`` or ``none`` means no TTS. Unset, the suite's
    XTTS engine (``ARGUS_XTTS_URL``, a base URL) is used at its ``/synthesise/stream``."""
    # Not peer_url: this is a stream endpoint with its path, or wyoming://, which peer_url would refuse. The suite-wide
    # fallback is below, through _peer(TTS_PEER).
    own = _env(declared.TTS_URL)
    if own:
        return "" if own.lower() in ("off", "none") else own
    base = _peer(TTS_PEER, None)
    return f"{base}{TTS_STREAM_PATH}" if base else ""


def _tts_services() -> tuple[str, ...]:
    """The other TTS services a voice may be picked from: ``ARGUS_MASK_TTS_SERVICES`` (comma-separated, each as
    ``ARGUS_MASK_TTS_URL`` is written), then the suite's XTTS engine when ``ARGUS_XTTS_URL`` names it, then Grok
    when ``ARGUS_GROK_URL`` does. Each is a stream endpoint or ``wyoming://host:port``; anything else is a
    :class:`ConfigError`, never skipped."""
    services = []
    for url in (u.strip() for u in _env(declared.TTS_SERVICES).split(",")):
        if not url:
            continue
        if not url.startswith(("http://", "https://", "wyoming://")):
            raise ConfigError(f"ARGUS_MASK_TTS_SERVICES {url!r}: each is an http(s):// or wyoming:// URL")
        services.append(url)
    for peer in (TTS_PEER, *TTS_EXTRA_PEERS):
        base = _peer(peer, None)
        if base and f"{base}{TTS_STREAM_PATH}" not in services:
            services.append(f"{base}{TTS_STREAM_PATH}")
    return tuple(services)


@dataclass(frozen=True)
class Settings:
    assets_dir: Path = Path("assets")
    driver: str = "energy"
    a2f_url: str = ""
    # The a2f server's A2F_TOKEN, sent on its WS /drive; empty sends none. Out of repr: it is a secret.
    a2f_token: str = field(default="", repr=False)
    tts_url: str = ""
    tts_voice: str = ""
    # More TTS services whose voices the editor offers beside tts_url's (the default one).
    tts_services: tuple[str, ...] = field(default_factory=tuple)
    fps: int = DEFAULT_FPS
    cors_origins: tuple[str, ...] = field(default_factory=tuple)
    # Host names (no port) a page may be served from and still write to its own server: a screen opening
    # http://morpheus:8109 names morpheus here. Any other name is refused, reads included (ADR 0012). An IP address and localhost need no entry. A name is not trusted
    # on its own, because under DNS rebinding an attacker's page sends its own name as both Origin and Host.
    trusted_hosts: tuple[str, ...] = field(default_factory=tuple)
    read_only: bool = False
    # The Voices page's voices (EditorSettings has the same), read to refuse a consented voice whose release no
    # longer covers it, and to label what it says. A voice made elsewhere has no record here and is not checked.
    voices_dir: Path = Path("voices")

    def __post_init__(self) -> None:
        if self.driver not in DRIVERS:
            raise ConfigError(f"ARGUS_MASK_DRIVER {self.driver!r}: choose from {', '.join(DRIVERS)}")
        if not 1 <= self.fps <= 120:
            raise ConfigError(f"ARGUS_MASK_FPS {self.fps}: must be between 1 and 120")

    @property
    def voice_services(self) -> tuple[str, ...]:
        """Every TTS service a voice may come from, the default first, each once."""
        return tuple(dict.fromkeys(u for u in (self.tts_url, *self.tts_services) if u))

    @classmethod
    def from_env(cls) -> Settings:
        try:
            from argus_cortex.server import env_flag  # noqa: PLC0415 - needs the [server] extra's starlette

            read_only = env_flag(declared.READ_ONLY)
        except ImportError:  # the same rule by hand: a flag that is neither on nor off is refused, never read as off
            raw = _env(declared.READ_ONLY).lower()
            if raw not in ("1", "true", "yes", "on", "0", "false", "no", "off"):
                raise ConfigError(f"ARGUS_MASK_READ_ONLY must be 1 or 0: it is set to {raw!r}") from None
            read_only = raw in ("1", "true", "yes", "on")
        except ValueError as exc:  # set, but not a flag value: cortex refuses it rather than leaving writes open
            raise ConfigError(f"ARGUS_MASK_READ_ONLY must be 1 or 0: {exc}") from exc
        raw_fps = _env(declared.FPS)
        try:
            fps = int(raw_fps)
        except ValueError as exc:
            raise ConfigError(f"ARGUS_MASK_FPS {raw_fps!r} is not a number") from exc
        return cls(
            assets_dir=Path(_env(declared.ASSETS_DIR)),
            driver=_env(declared.DRIVER).lower(),
            a2f_url=_env(declared.A2F_URL),
            a2f_token=_env(declared.A2F_TOKEN),
            tts_url=_tts_url(),
            tts_voice=_env(declared.TTS_VOICE),
            tts_services=_tts_services(),
            fps=fps,
            cors_origins=tuple(o.strip().rstrip("/") for o in _env(declared.CORS_ORIGINS).split(",") if o.strip()),
            trusted_hosts=tuple(h.strip().lower() for h in _env(declared.TRUSTED_HOSTS).split(",") if h.strip()),
            read_only=read_only,
            voices_dir=Path(_env(declared.VOICES_DIR)),
        )


def _origin(raw: str) -> str:
    """*raw* as a browser writes an ``Origin``: scheme, host and port alone."""
    try:
        url = urlsplit(raw)
        port = url.port
    except ValueError as exc:
        raise ConfigError(
            f"ARGUS_MASK_EDITOR_UI_ORIGINS {raw!r}: give the UI's origin alone, like https://mask-editor.example.org"
        ) from exc
    plain = url.scheme in ("http", "https") and url.hostname and port != -1 and not (url.username or url.password)
    if not plain or url.path not in ("", "/") or url.query or url.fragment or "*" in raw:
        raise ConfigError(
            f"ARGUS_MASK_EDITOR_UI_ORIGINS {raw!r}: give the UI's origin alone, like https://mask-editor.example.org"
        )
    return f"{url.scheme}://{url.netloc}".lower()


def _editor_pages() -> bool:
    raw = _env(declared.EDITOR_PAGES).lower()
    if raw not in ("1", "true", "yes", "on", "0", "false", "no", "off"):
        raise ConfigError(f"ARGUS_MASK_EDITOR_PAGES must be 1 or 0: it is set to {raw!r}")
    return raw in ("1", "true", "yes", "on")


def _cache_size() -> int:
    raw = _env(declared.BUILD_CACHE)
    try:
        size = int(raw)
    except ValueError as exc:
        raise ConfigError(f"ARGUS_MASK_BUILD_CACHE {raw!r} is not a number") from exc
    if not 0 <= size <= 1000:
        raise ConfigError(f"ARGUS_MASK_BUILD_CACHE {size}: must be between 0 and 1000")
    return size


def _number(setting: Setting, low: float, high: float) -> float:
    raw = _env(setting)
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{setting.name} {raw!r} is not a number") from exc
    if not low <= value <= high:
        raise ConfigError(f"{setting.name} {value:g}: must be between {low:g} and {high:g}")
    return value


# lam/ is beside src/ in a checkout, and is not part of the package: an installed editor names it itself.
LAM_SCRIPT_IN_CHECKOUT = Path(__file__).resolve().parents[2] / "lam" / "make_heads.sh"


@dataclass(frozen=True)
class LamSettings:
    """What a guided face's LAM build needs (``editor/lam_build.py``, ``lam/README.md``). Unset, no build runs."""

    # lam/make_heads.sh: the checked pipeline, run as a process and never imported.
    script: Path | None = None
    lam_dir: Path | None = None  # the aigc3d/LAM checkout, with its model_zoo
    flame_open: Path | None = None  # flame2023_Open.pkl
    image: str = "argus-mask-lam"
    blender: str = "blender"  # Blender 4.5, for LAM's FBX-to-GLB step
    docker: str = "docker"  # make_heads.sh calls docker by that name, so no setting changes it
    # Host memory that must be free before a build, and the floor under which a running one is stopped: a build
    # on a host short of memory has taken the whole machine down.
    min_free_gb: float = 12.0
    stop_free_gb: float = 2.0
    timeout_s: float = 1800.0  # about 2 minutes a head; the shape fit adds about 10
    cache: int = 20  # heads kept, by portrait and pipeline: the same portrait gives the same head. 0: none.

    @classmethod
    def from_env(cls) -> LamSettings:
        script, lam_dir, flame = _env(declared.LAM_SCRIPT), _env(declared.LAM_DIR), _env(declared.FLAME_OPEN)
        if script:
            found: Path | None = Path(script).expanduser()
        else:
            found = LAM_SCRIPT_IN_CHECKOUT if LAM_SCRIPT_IN_CHECKOUT.is_file() else None
        return cls(
            script=found,
            lam_dir=Path(lam_dir).expanduser() if lam_dir else None,
            flame_open=Path(flame).expanduser() if flame else None,
            image=_env(declared.LAM_IMAGE),
            blender=_env(declared.LAM_BLENDER) or _env(declared.BLENDER),
            min_free_gb=_number(declared.LAM_MIN_FREE_GB, 1, 1024),
            stop_free_gb=_number(declared.LAM_STOP_FREE_GB, 0, 1024),
            timeout_s=_number(declared.LAM_TIMEOUT_S, 60, 86400),
            cache=int(_number(declared.LAM_CACHE, 0, 1000)),
        )


# DINOv2-base (Apache-2.0), what argus-proof scores likeness with: optional identity score for a guided head (#169).
DINOV2_IN_CACHE = Path.home() / ".cache" / "argus-mask" / "dinov2-base"
# lam/likeness.py lives beside make_heads.sh; the likeness job runs it in the LAM image (MediaPipe + torch).
LIKENESS_SCRIPT_IN_CHECKOUT = Path(__file__).resolve().parents[2] / "lam" / "likeness.py"


@dataclass(frozen=True)
class LikenessSettings:
    """What a guided face's likeness step needs (``editor/likeness.py``, ``lam/likeness.py``)."""

    script: Path | None = None  # lam/likeness.py
    image: str = "argus-mask-lam"  # MediaPipe and DINOv2 run in here
    docker: str = "docker"
    dinov2: Path | None = None  # a DINOv2 checkpoint folder (model.safetensors); unset: identity is skipped
    timeout_s: float = 300.0

    @classmethod
    def from_env(cls) -> LikenessSettings:
        script, dinov2 = _env(declared.LIKENESS_SCRIPT), _env(declared.DINOV2)
        if script:
            found: Path | None = Path(script).expanduser()
        else:
            found = LIKENESS_SCRIPT_IN_CHECKOUT if LIKENESS_SCRIPT_IN_CHECKOUT.is_file() else None
        if dinov2:
            weights: Path | None = Path(dinov2).expanduser()
        else:
            weights = DINOV2_IN_CACHE if (DINOV2_IN_CACHE / "model.safetensors").is_file() else None
        return cls(
            script=found,
            image=_env(declared.LIKENESS_IMAGE) or _env(declared.LAM_IMAGE),
            dinov2=weights,
            timeout_s=_number(declared.LIKENESS_TIMEOUT_S, 30, 3600),
        )


REST_SCRIPT_IN_CHECKOUT = Path(__file__).resolve().parents[2] / "lam" / "fit_rest.py"
LANDMARKER_IN_CACHE = Path.home() / ".cache" / "argus-mask" / "face_landmarker.task"


@dataclass(frozen=True)
class SourceSettings:
    """What a guided face's source step needs (``editor/source.py``, argus-darkroom)."""

    darkroom_url: str = DEFAULT_DARKROOM_URL
    policy: str = "default"
    width: int = 1024
    height: int = 1280
    timeout_s: float = 900.0
    restyle_denoise: float = 0.7

    @classmethod
    def from_env(cls) -> SourceSettings:
        return cls(
            darkroom_url=_peer("darkroom", declared.DARKROOM_URL, DEFAULT_DARKROOM_URL),
            policy=_env(declared.DARKROOM_POLICY),
            width=int(_number(declared.PORTRAIT_WIDTH, 256, 2048)),
            height=int(_number(declared.PORTRAIT_HEIGHT, 256, 2048)),
            timeout_s=_number(declared.DARKROOM_TIMEOUT_S, 30, 7200),
            restyle_denoise=_number(declared.RESTYLE_DENOISE, 0.05, 1.0),
        )


@dataclass(frozen=True)
class PortraitSettings:
    """What a guided face's portrait checks need (``editor/portrait.py``, #168)."""

    # Unset: the curator-owned checks are ``not_checked`` (required) and block the build.
    curator_url: str = ""
    # Unset: OCR is ``not_checked`` (required) and blocks the build.
    ocr_url: str = ""
    landmarker: Path | None = None  # MediaPipe face_landmarker.task; unset: expression/light/temples skip
    min_side_px: int = 512  # refuse a portrait shorter than this on either side
    min_face_frac: float = 0.15  # face box short side vs image short side (when landmarks available)
    photo_laplacian: float = 80.0  # above this, treat an unknown upload as a photograph (advisory)
    ocr_min_score: float = 0.5
    timeout_s: float = 120.0

    @classmethod
    def from_env(cls) -> PortraitSettings:
        model = _env(declared.LANDMARKER)
        if model:
            landmarker: Path | None = Path(model).expanduser()
        else:
            landmarker = LANDMARKER_IN_CACHE if LANDMARKER_IN_CACHE.is_file() else None
        return cls(
            curator_url=_peer("curator", declared.CURATOR_URL),
            ocr_url=_peer("ocr", declared.OCR_URL),
            landmarker=landmarker,
            min_side_px=int(_number(declared.PORTRAIT_MIN_SIDE_PX, 64, 4096)),
            min_face_frac=_number(declared.PORTRAIT_MIN_FACE_FRAC, 0.01, 1.0),
            photo_laplacian=_number(declared.PORTRAIT_PHOTO_LAPLACIAN, 1.0, 10_000.0),
            ocr_min_score=_number(declared.OCR_MIN_SCORE, 0.0, 1.0),
            timeout_s=_number(declared.PORTRAIT_TIMEOUT_S, 10, 3600),
        )


TURNS_SCRIPT_IN_CHECKOUT = Path(__file__).resolve().parents[2] / "lam" / "measure_turns.py"
SPEECH_SCRIPT_IN_CHECKOUT = Path(__file__).resolve().parents[2] / "lam" / "measure_speech.py"
SPEECH_TAKE_IN_PACKAGE = Path(__file__).resolve().parent / "editor" / "page" / "talk.json"


@dataclass(frozen=True)
class TurnsSettings:
    """What a guided face's turns step needs (``editor/turns.py``, ``lam/measure_turns.py``, #170)."""

    script: Path | None = None
    size: int = 512
    threshold: float = 0.18
    timeout_s: float = 600.0
    uv: str = "uv"

    @classmethod
    def from_env(cls) -> TurnsSettings:
        script = _env(declared.TURNS_SCRIPT)
        if script:
            found: Path | None = Path(script).expanduser()
        else:
            found = TURNS_SCRIPT_IN_CHECKOUT if TURNS_SCRIPT_IN_CHECKOUT.is_file() else None
        return cls(
            script=found,
            size=int(_number(declared.TURNS_SIZE, 128, 2048)),
            threshold=_number(declared.TURNS_GAP, 0.01, 1.0),
            timeout_s=_number(declared.TURNS_TIMEOUT_S, 30, 3600),
            uv=_env(declared.UV),
        )


@dataclass(frozen=True)
class AgeSettings:
    """What a guided face's age step needs (``editor/age.py``, curator ``POST /faces``, #172)."""

    curator_url: str = ""
    older_years: float = 7.0  # head − portrait; #151 photo ≈ +10, character ≈ 0
    timeout_s: float = 120.0

    @classmethod
    def from_env(cls) -> AgeSettings:
        return cls(
            curator_url=_peer("curator", declared.CURATOR_URL),
            older_years=_number(declared.AGE_OLDER_YEARS, 1.0, 30.0),
            timeout_s=_number(declared.AGE_TIMEOUT_S, 10, 3600),
        )


@dataclass(frozen=True)
class SpeechSettings:
    """What a guided face's speech eval needs (``editor/speech.py``, ``lam/measure_speech.py``, #171)."""

    script: Path | None = None
    take: Path | None = None  # talk.json: fixed Audio2Face weights, no TTS
    landmarker: Path | None = None
    reference: str = "splat-01"  # face id under assets; absent → #161 after baseline
    size: int = 512
    stride: int = 2
    timeout_s: float = 900.0
    uv: str = "uv"

    @classmethod
    def from_env(cls) -> SpeechSettings:
        script, take, model = _env(declared.SPEECH_SCRIPT), _env(declared.SPEECH_TAKE), _env(declared.LANDMARKER)
        if script:
            found: Path | None = Path(script).expanduser()
        else:
            found = SPEECH_SCRIPT_IN_CHECKOUT if SPEECH_SCRIPT_IN_CHECKOUT.is_file() else None
        if take:
            take_path: Path | None = Path(take).expanduser()
        else:
            take_path = SPEECH_TAKE_IN_PACKAGE if SPEECH_TAKE_IN_PACKAGE.is_file() else None
        if model:
            landmarker: Path | None = Path(model).expanduser()
        else:
            landmarker = LANDMARKER_IN_CACHE if LANDMARKER_IN_CACHE.is_file() else None
        return cls(
            script=found,
            take=take_path,
            landmarker=landmarker,
            reference=_env(declared.SPEECH_REFERENCE),
            size=int(_number(declared.SPEECH_SIZE, 128, 2048)),
            stride=int(_number(declared.SPEECH_STRIDE, 1, 30)),
            timeout_s=_number(declared.SPEECH_TIMEOUT_S, 60, 7200),
            uv=_env(declared.UV),
        )


@dataclass(frozen=True)
class RestSettings:
    """What a guided face's rest fit needs (``editor/rest_fit.py``, ``lam/fit_rest.py``)."""

    script: Path | None = None  # lam/fit_rest.py
    landmarker: Path | None = None  # MediaPipe face_landmarker.task
    timeout_s: float = 600.0  # about 3½ minutes a head on CPU
    generations: int = 20
    # uv installs pillow and mediapipe for the script when the editor's env has neither (#169).
    uv: str = "uv"

    @classmethod
    def from_env(cls) -> RestSettings:
        script, model = _env(declared.REST_SCRIPT), _env(declared.LANDMARKER)
        if script:
            found: Path | None = Path(script).expanduser()
        else:
            found = REST_SCRIPT_IN_CHECKOUT if REST_SCRIPT_IN_CHECKOUT.is_file() else None
        if model:
            landmarker: Path | None = Path(model).expanduser()
        else:
            landmarker = LANDMARKER_IN_CACHE if LANDMARKER_IN_CACHE.is_file() else None
        return cls(
            script=found,
            landmarker=landmarker,
            timeout_s=_number(declared.REST_TIMEOUT_S, 60, 7200),
            generations=int(_number(declared.REST_GENERATIONS, 1, 200)),
            uv=_env(declared.UV),
        )


MPFB_DATA_UNDER_USER = Path("extensions/.user/user_default/mpfb/data")


@dataclass(frozen=True)
class EditorSettings:
    """The face editor's own settings. It also reads :class:`Settings` for the assets root and the guards."""

    blender: str = "blender"
    # Blender's user directory (BLENDER_USER_RESOURCES), where MPFB and its asset packs are installed.
    blender_user: Path | None = None
    # MPFB's data directory, if it is not the usual place under blender_user.
    mpfb_data: Path | None = None
    build_timeout_s: float = 300.0
    # Builds kept so that asking for one again (undo, redo) copies it instead of running Blender. 0: none.
    build_cache: int = 40
    # How the editor reaches the server (to check an exported face and send a test), and the origin a
    # screen opens the viewer at: the TLS proxy, on a LAN. The viewer's defaults to the server's.
    server_url: str = f"http://127.0.0.1:{DEFAULT_PORT}"
    viewer_url: str = ""
    # Where the Broadcast page's recordings go: an MP4 per broadcast, its WAV and take beside it.
    # Not under the assets root, where the server would take a directory for a face.
    recordings_dir: Path = Path("recordings")
    voices_dir: Path = Path("voices")  # the Voices page: checked clips, and each voice's record and source clips
    # The address the editor is bound to (`argus-mask editor --host`): off loopback, a change always needs the token.
    host: str = "127.0.0.1"
    # Where a UI of its own may be served from (docs/editor-ui.md): it reads, and writes with ARGUS_MASK_EDITOR_TOKEN.
    ui_origins: tuple[str, ...] = ()
    pages: bool = True  # False: the API and the viewer's modules alone

    def __post_init__(self) -> None:
        for name in ("server_url", "viewer_url"):
            value = getattr(self, name)
            if value and not value.startswith(("http://", "https://")):
                raise ConfigError(f"ARGUS_MASK_{name.upper()} {value!r}: must be an http:// or https:// URL")

    @property
    def viewer(self) -> str:
        """The origin a screen opens the viewer at."""
        return (self.viewer_url or self.server_url).rstrip("/")

    @property
    def data_dir(self) -> Path | None:
        if self.mpfb_data is not None:
            return self.mpfb_data
        return self.blender_user / MPFB_DATA_UNDER_USER if self.blender_user is not None else None

    @classmethod
    def from_env(cls) -> EditorSettings:
        user = _env(declared.BLENDER_USER) or _env(declared.BLENDER_USER_RESOURCES)
        data = _env(declared.MPFB_DATA)
        raw_timeout = _env(declared.BUILD_TIMEOUT_S)
        try:
            timeout = float(raw_timeout)
        except ValueError as exc:
            raise ConfigError(f"ARGUS_MASK_BUILD_TIMEOUT_S {raw_timeout!r} is not a number") from exc
        if not 10 <= timeout <= 3600:
            raise ConfigError(f"ARGUS_MASK_BUILD_TIMEOUT_S {timeout}: must be between 10 and 3600")
        return cls(
            blender=_env(declared.BLENDER),
            blender_user=Path(user) if user else None,
            mpfb_data=Path(data) if data else None,
            build_timeout_s=timeout,
            build_cache=_cache_size(),
            server_url=_env(declared.SERVER_URL).rstrip("/"),
            viewer_url=_env(declared.VIEWER_URL).rstrip("/"),
            recordings_dir=Path(_env(declared.RECORDINGS_DIR)),
            voices_dir=Path(_env(declared.VOICES_DIR)),
            ui_origins=tuple(_origin(o.strip()) for o in _env(declared.EDITOR_UI_ORIGINS).split(",") if o.strip()),
            pages=_editor_pages(),
        )
