"""Every variable mask reads, declared once (cortex ADR-0010). ``.env.example`` is generated from :data:`SETTINGS`,
and CI fails when the two differ (``make env-example`` writes it)::

    python -m argus_cortex.settings --env-example argus_mask.declared:SETTINGS

Mask's own variables are ``ARGUS_MASK_<NAME>``. Each value comes from the process environment, else the Argus suite
file; blank is unset. ``argus_mask.config`` turns them into the settings the server and the editor use.

Some names here are read by ``compose.yaml`` alone (:data:`COMPOSE`): they are declared so that ``.env.example``
documents them. Read elsewhere, and not declared:

* cortex's own (``ARGUS_GPU_COORDINATOR``, ``ARGUS_PEER``, ``ARGUS_BUILD``, the peers' ``ARGUS_<PEER>_URL``);
* ``A2F_*`` in ``a2f/`` and ``ARGUS_LAM_MODELS`` in ``lam/``: those run in images without argus-cortex, so they read
  ``os.environ`` (``a2f/README.md`` lists the first);
* ``PLAYWRIGHT_BROWSERS_PATH``, handed on to a subprocess (``editor/scripts.py``).
"""

from __future__ import annotations

from argus_cortex.peers import peer_token_env
from argus_cortex.settings import Setting, service_env

_SERVER = "Server"
_A2F = "Audio2Face driver"
_TTS = "Text to speech"
_BROKER = "GPU broker"
COMPOSE = "Docker compose (read by compose.yaml, not by mask)"
_EDITOR = "Face editor (runs on the host: compose.yaml passes none of this on)"
_SOURCE = "Guided head builder: source portrait and its checks (editor)"
_LAM = "Guided head builder: LAM build (editor, lam/README.md)"
_SCORES = "Guided head builder: likeness, rest, turns, speech and age (editor)"


def _mask(name: str, help: str, section: str, **kw) -> Setting:  # noqa: A002, ANN003 - Setting's own field names
    return Setting(service_env("mask", name), help, section=section, **kw)


# ── Server ───────────────────────────────────────────────────────────
ASSETS_DIR = _mask(
    "ASSETS_DIR",
    "Where the faces live: one directory per face, each a .glb and a manifest.json. In the image this is /assets;\n"
    "with compose, set the host directory mounted there, ASSETS_DIR, instead.",
    _SERVER,
    default="assets",
)
DRIVER = _mask(
    "DRIVER",
    "energy: mouth from loudness, CPU only, crude. a2f: the Audio2Face server below.\n"
    "compose.yaml still reads the older DRIVER from .env.",
    _SERVER,
    default="energy",
)
FPS = _mask(
    "FPS",
    "Animation frames per second, 1 to 120. The viewer interpolates up to the screen's refresh rate.\n"
    "compose.yaml still reads the older FPS from .env.",
    _SERVER,
    default="30",
)
CORS_ORIGINS = _mask(
    "CORS_ORIGINS",
    "Browser origins allowed to open the sockets and to write, comma-separated. Behind a TLS proxy, name the proxy's\n"
    "origin. compose.yaml still reads the older CORS_ORIGINS from .env.",
    _SERVER,
    example="https://mask.example.org",
)
TRUSTED_HOSTS = _mask(
    "TRUSTED_HOSTS",
    "Host names (no port) screens open the viewer at, comma-separated: a screen at http://<LAN_HOST>:8109 needs\n"
    "<LAN_HOST> here, or the server and the editor answer it 403, reads included. An IP address, localhost, mask and\n"
    "argus-mask need no entry, except for a page opened at mask or argus-mask. A name is not trusted on its own:\n"
    "under DNS rebinding another site's page could use it.\n"
    "compose.yaml still reads the older TRUSTED_HOSTS from .env.",
    _SERVER,
)
READ_ONLY = _mask(
    "READ_ONLY",
    "1 refuses every audio source, and the editor's builds; viewers still connect. A value that is not a flag stops\n"
    "the server from starting. compose.yaml still reads the older READ_ONLY from .env.",
    _SERVER,
    default="0",
    example="1",
)
VOICES_DIR = _mask(
    "VOICES_DIR",
    "The Voices page's checked clips, and each voice's record. The server and `argus-mask say` read it too, to refuse\n"
    "a consenting speaker's voice once their release no longer covers it. compose.yaml neither mounts nor passes it.",
    _SERVER,
    default="voices",
)

# ── Audio2Face driver ────────────────────────────────────────────────
A2F_URL = _mask(
    "A2F_URL",
    "The Audio2Face server, for the a2f driver: http://a2f:8112 with `docker compose --profile a2f`.\n"
    "compose.yaml still reads the older A2F_URL from .env.",
    _A2F,
    example="http://127.0.0.1:8112",
)
A2F_TOKEN = _mask(
    "A2F_TOKEN",
    "The Audio2Face server's own A2F_TOKEN, sent on its WS /drive: it refuses every stream without one. With compose,\n"
    "set A2F_TOKEN (below) once instead: it configures both ends.",
    _A2F,
    secret=True,
)
# drivers/a2f.py reads this from os.environ itself: a change to that file makes the demo's clips stale
# (demo/docs_page.py, ENGINE), so moving it to Setting.get() waits for the next time they are re-recorded.
A2F_INSECURE_TOKEN = _mask(
    "A2F_INSECURE_TOKEN",
    "1 lets that token go over plain http:// to another machine, where anything on the path can read it. Only for a\n"
    "link that is already encrypted (a2f/README.md). Any other value refuses. Read from the environment only, never the\n"
    "suite file.",
    _A2F,
)

# ── Text to speech ───────────────────────────────────────────────────
TTS_URL = _mask(
    "TTS_URL",
    "The TTS stream endpoint for POST /speak, `argus-mask say` and the editor (/push needs none), or\n"
    "wyoming://host:port. From inside the container, a service on this host is http://host.docker.internal:<port>/...\n"
    "Unset: the suite's XTTS engine when ARGUS_XTTS_URL names one (its base URL; mask adds /synthesise/stream).\n"
    "`off` for no TTS whatever the suite says. compose.yaml still reads the older TTS_URL from .env.",
    _TTS,
    example="http://127.0.0.1:8034/synthesise/stream",
)
TTS_SERVICES = _mask(
    "TTS_SERVICES",
    "More TTS services the editor's Broadcast page offers voices from, comma-separated, each written as the one above.\n"
    "The suite's XTTS (ARGUS_XTTS_URL) and Grok (ARGUS_GROK_URL, billed per character) are added when it names them.",
    _TTS,
    example="http://192.0.2.10:8141/synthesise/stream,wyoming://192.0.2.10:10200",
)
TTS_VOICE = _mask(
    "TTS_VOICE",
    "The voice asked for when a request names none: a stored clone's name, a speaker number, or speaker:<name>.\n"
    "compose.yaml still reads the older TTS_VOICE from .env.",
    _TTS,
)
TTS_CLONE_TOKEN = _mask(
    "TTS_CLONE_TOKEN",
    "argus-mask's token for argus-echo's clone routes: the one echo lists as argus-mask:<token> in its\n"
    "ECHO_CLONE_TOKENS. Making or deleting a voice, speaking in one mask made, or any Grok speech needs it.",
    _TTS,
    secret=True,
)
ECHO_API_TOKEN = Setting(
    "ECHO_API_TOKEN",
    "argus-echo's caller token, under echo's own name so the suite file sets it once. Echo requires it for all speech\n"
    "when its port is not on loopback. Sent only to the TTS services configured here or named by the suite.",
    secret=True,
    section=_TTS,
)
PLAIN_HTTP_KEY_HOSTS = Setting(
    "ARGUS_PLAIN_HTTP_KEY_HOSTS",
    "Hosts that may be sent a token over plain http (host or host:port, comma-separated; suite-wide, read by\n"
    "argus-cortex): the GPU broker, curator and the TTS services. Better: give them https:// addresses.",
    example="192.0.2.10:8141",
    section=_TTS,
)

# ── GPU broker: cortex's names, shared by every GPU service ──────────
GPU_BROKER_URL = Setting(
    "ARGUS_GPU_BROKER_URL",
    "Mask's own process uses no GPU; it leases for the GPU work it asks of others (gpu-tenant.yaml): Audio2Face while\n"
    "a face speaks, a TTS service making a voice, and LAM builds. The URL and token are all it takes: mask registers\n"
    "gpu-tenant.yaml with the broker at startup. Without a URL it takes no leases. Prefer https://; plain http:// on a\n"
    "LAN host needs that host in ARGUS_PLAIN_HTTP_KEY_HOSTS.",
    example="https://broker.example.org:8120",
    section=_BROKER,
)
GPU_BROKER_TOKEN = Setting(
    "ARGUS_GPU_BROKER_TOKEN",
    "The suite's shared caller token (Authorization: Bearer). The host's .env or the suite file only.",
    secret=True,
    section=_BROKER,
)

# ── Compose only: nothing in the package reads these ─────────────────
COMPOSE_ASSETS_DIR = Setting(
    "ASSETS_DIR", "The host directory of faces, mounted read-only at /assets.", default="./assets", section=COMPOSE
)
MASK_PUBLISH = Setting(
    "MASK_PUBLISH",
    "Host address the server is published on. 127.0.0.1 keeps it on this machine.",
    default="127.0.0.1:8109",
    section=COMPOSE,
)
MASK_TAG = Setting("MASK_TAG", "The argus-mask image's tag.", default="latest", section=COMPOSE)
A2F_SERVER_TOKEN = Setting(
    "A2F_TOKEN",
    "The shared secret the a2f server asks for on WS /drive; compose.yaml gives it to mask too. Required with\n"
    "`--profile a2f` (e.g. `openssl rand -hex 32`): blank, the a2f server refuses every stream.",
    secret=True,
    section=COMPOSE,
)
A2F_MODEL = Setting(
    "A2F_MODEL", "Which character's Audio2Face model: james, mark or claire.", default="james", section=COMPOSE
)
A2F_GPU_SOLVER = Setting(
    "A2F_GPU_SOLVER", "1 runs the Audio2Face solver on the GPU.", default="0", example="1", section=COMPOSE
)
A2F_PUBLISH = Setting(
    "A2F_PUBLISH",
    "Host address the a2f server is published on. Beyond loopback use only a private or VPN address, never 0.0.0.0:\n"
    "its token crosses in the clear and its /health has no authentication.",
    default="127.0.0.1:8112",
    section=COMPOSE,
)
A2F_TAG = Setting("A2F_TAG", "The tag the locally built a2f image gets.", default="dev", section=COMPOSE)

# ── Face editor ──────────────────────────────────────────────────────
BLENDER = _mask(
    "BLENDER",
    "The editor's Blender binary. Set the editor's variables in its environment (~/.config/argus/mask-editor.env,\n"
    "deploy/README.md) or your shell. There, a service on the same machine is localhost: host.docker.internal\n"
    "resolves only inside a container.",
    _EDITOR,
    default="blender",
)
BLENDER_USER = _mask(
    "BLENDER_USER",
    "Blender's user directory, holding MPFB and its asset packs. Unset: BLENDER_USER_RESOURCES.",
    _EDITOR,
)
BLENDER_USER_RESOURCES = Setting(
    "BLENDER_USER_RESOURCES",
    "Blender's own name for that directory, used when ARGUS_MASK_BLENDER_USER is unset.",
    section=_EDITOR,
)
MPFB_DATA = _mask(
    "MPFB_DATA", "MPFB's data directory, if it is not the usual place under Blender's user directory.", _EDITOR
)
BUILD_TIMEOUT_S = _mask(
    "BUILD_TIMEOUT_S", "The editor stops a build that takes longer, in seconds.", _EDITOR, default="300"
)
BUILD_CACHE = _mask(
    "BUILD_CACHE",
    "Builds the editor keeps (about 6 MB each), so undo and repeats skip Blender. 0 keeps none.",
    _EDITOR,
    default="40",
)
SERVER_URL = _mask(
    "SERVER_URL",
    "How the editor reaches the server, to check a face and send a test.",
    _EDITOR,
    default="http://127.0.0.1:8109",
)
VIEWER_URL = _mask(
    "VIEWER_URL",
    "The origin screens open the viewer at (the TLS proxy, on a LAN). Unset: the server URL.",
    _EDITOR,
    example="https://mask.example.org",
)
RECORDINGS_DIR = _mask(
    "RECORDINGS_DIR",
    "Where the Broadcast page's recordings go (an MP4, its WAV and take).",
    _EDITOR,
    default="recordings",
)
EDITOR_TOKEN = _mask(
    "EDITOR_TOKEN",
    "A token every change through the editor then needs, as Authorization: Bearer; its pages ask for it once per tab.\n"
    "Reads stay open. Unset: an editor on loopback needs none, and one on any other --host refuses every change.\n"
    "Make one with `openssl rand -hex 32`.",
    _EDITOR,
    secret=True,
)
EDITOR_UI_ORIGINS = _mask(
    "EDITOR_UI_ORIGINS",
    "Origins of an editor UI served elsewhere (docs/editor-ui.md), comma-separated: scheme, host and port, never *.\n"
    "They may read from the editor, and write with ARGUS_MASK_EDITOR_TOKEN; without that token their writes are refused.",
    _EDITOR,
    example="https://mask-editor.example.org",
)
EDITOR_PAGES = _mask(
    "EDITOR_PAGES",
    "0 serves the editor's API and the viewer's modules without its pages, for a UI served elsewhere.",
    _EDITOR,
    default="1",
    example="0",
)
UV = _mask("UV", "The uv binary that runs the lam/ measuring scripts.", _EDITOR, default="uv")

# ── Guided head builder: source portrait and its checks ──────────────
DARKROOM_URL = _mask(
    "DARKROOM_URL",
    "argus-darkroom, for a guided source (generate, pick, restyle) and `argus-mask plate`. Unset: ARGUS_DARKROOM_URL,\n"
    "then http://localhost:8106. `off` turns it off for mask; a value that is not an http(s) URL stops startup. The\n"
    "two peers below work the same way.",
    _SOURCE,
    example="http://localhost:8106",
)
DARKROOM_POLICY = _mask(
    "DARKROOM_POLICY",
    "Enforcing policy a source portrait's darkroom record must carry.",
    _SOURCE,
    default="default",
)
DARKROOM_TIMEOUT_S = _mask(
    "DARKROOM_TIMEOUT_S", "How long one darkroom generation may take, in seconds.", _SOURCE, default="900"
)
PORTRAIT_WIDTH = _mask("PORTRAIT_WIDTH", "Width asked of darkroom, in pixels.", _SOURCE, default="1024")
PORTRAIT_HEIGHT = _mask("PORTRAIT_HEIGHT", "Height asked of darkroom, in pixels.", _SOURCE, default="1280")
RESTYLE_DENOISE = _mask(
    "RESTYLE_DENOISE",
    "Image-to-image denoise when restyling a source into a style template.",
    _SOURCE,
    default="0.7",
)
CURATOR_URL = _mask(
    "CURATOR_URL",
    "argus-curator, for the portrait and age checks. Unset: ARGUS_CURATOR_URL; with neither, those checks are\n"
    "not_checked, which blocks the build.",
    _SOURCE,
    example="http://localhost:8101",
)
CURATOR_API_TOKEN = Setting(
    peer_token_env("curator"),  # ARGUS_CURATOR_API_TOKEN: curator's server checks it, mask sends it
    "Curator's service token (cortex ADR-0012), suite-wide: curator checks it on every write, and the editor sends it\n"
    "on every curator call. Best kept in the suite file.",
    secret=True,
    section=_SOURCE,
)
OCR_URL = _mask(
    "OCR_URL",
    "argus-retina's OCR server, for text and signatures in a portrait. Unset: ARGUS_OCR_URL; with neither, text is\n"
    "not_checked, which blocks the build.",
    _SOURCE,
    example="http://localhost:8133",
)
OCR_MIN_SCORE = _mask("OCR_MIN_SCORE", "Text read with a lower score is ignored, 0 to 1.", _SOURCE, default="0.5")
PORTRAIT_MIN_SIDE_PX = _mask(
    "PORTRAIT_MIN_SIDE_PX",
    "Refuse a guided source portrait shorter than this on either side.",
    _SOURCE,
    default="512",
)
PORTRAIT_MIN_FACE_FRAC = _mask(
    "PORTRAIT_MIN_FACE_FRAC",
    "Smallest face box, as a fraction of the image's short side.",
    _SOURCE,
    default="0.15",
)
PORTRAIT_PHOTO_LAPLACIAN = _mask(
    "PORTRAIT_PHOTO_LAPLACIAN",
    "Sharpness above which an upload of unknown origin is treated as a photograph (advisory).",
    _SOURCE,
    default="80",
)
PORTRAIT_TIMEOUT_S = _mask(
    "PORTRAIT_TIMEOUT_S", "Timeout of the portrait checks' calls, in seconds.", _SOURCE, default="120"
)

# ── Guided head builder: LAM build ───────────────────────────────────
LAM_DIR = _mask(
    "LAM_DIR", "The LAM checkout with its model_zoo. Unset, no LAM head is built.", _LAM, example="/path/to/LAM"
)
FLAME_OPEN = _mask(
    "FLAME_OPEN",
    "FLAME 2023 Open. The pipeline refuses any other FLAME.",
    _LAM,
    example="/path/to/flame2023_Open.pkl",
)
LAM_IMAGE = _mask("LAM_IMAGE", "The image the pipeline runs in.", _LAM, default="argus-mask-lam")
LAM_SCRIPT = _mask(
    "LAM_SCRIPT",
    "The pipeline, lam/make_heads.sh. Unset: the checkout's. An installed editor names a checkout's, here and for the\n"
    "other *_SCRIPT variables below.",
    _LAM,
)
LAM_BLENDER = _mask("LAM_BLENDER", "Blender 4.5, for LAM's FBX-to-GLB step. Unset: ARGUS_MASK_BLENDER.", _LAM)
LAM_MIN_FREE_GB = _mask(
    "LAM_MIN_FREE_GB", "Host memory that must be free before a LAM build starts.", _LAM, default="12"
)
LAM_STOP_FREE_GB = _mask(
    "LAM_STOP_FREE_GB", "A running LAM build is stopped when free host memory falls under this.", _LAM, default="2"
)
LAM_TIMEOUT_S = _mask(
    "LAM_TIMEOUT_S", "The editor stops a LAM build that takes longer, in seconds.", _LAM, default="1800"
)
LAM_CACHE = _mask(
    "LAM_CACHE",
    "LAM heads kept (about 4 MB each) by portrait and pipeline, so the same portrait is not built twice. 0 keeps none.",
    _LAM,
    default="20",
)

# ── Guided head builder: scores ──────────────────────────────────────
LIKENESS_SCRIPT = _mask("LIKENESS_SCRIPT", "Unset: the checkout's lam/likeness.py.", _SCORES)
LIKENESS_IMAGE = _mask(
    "LIKENESS_IMAGE", "Image that runs it (MediaPipe and torch). Unset: ARGUS_MASK_LAM_IMAGE.", _SCORES
)
LIKENESS_TIMEOUT_S = _mask(
    "LIKENESS_TIMEOUT_S", "The editor stops a likeness job that takes longer, in seconds.", _SCORES, default="300"
)
DINOV2 = _mask(
    "DINOV2",
    "DINOv2-base checkpoint folder, for the identity score. Unset: the copy in ~/.cache/argus-mask if there is one,\n"
    "else identity is skipped.",
    _SCORES,
)
LANDMARKER = _mask(
    "LANDMARKER",
    "MediaPipe's face_landmarker.task, for the portrait checks, the rest fit and the speech check. Unset: the copy in\n"
    "~/.cache/argus-mask if there is one.",
    _SCORES,
)
REST_SCRIPT = _mask("REST_SCRIPT", "Unset: the checkout's lam/fit_rest.py.", _SCORES)
REST_TIMEOUT_S = _mask(
    "REST_TIMEOUT_S", "The editor stops a rest fit that takes longer, in seconds.", _SCORES, default="600"
)
REST_GENERATIONS = _mask("REST_GENERATIONS", "Evolution generations of the rest fit.", _SCORES, default="20")
TURNS_SCRIPT = _mask("TURNS_SCRIPT", "Unset: the checkout's lam/measure_turns.py.", _SCORES)
TURNS_SIZE = _mask("TURNS_SIZE", "Viewer capture size for turn checks, in pixels.", _SCORES, default="512")
TURNS_GAP = _mask(
    "TURNS_GAP", "Skin-share rise against the front view that counts as a hairline gap.", _SCORES, default="0.18"
)
TURNS_TIMEOUT_S = _mask(
    "TURNS_TIMEOUT_S", "The editor stops a turns job that takes longer, in seconds.", _SCORES, default="600"
)
SPEECH_SCRIPT = _mask("SPEECH_SCRIPT", "Unset: the checkout's lam/measure_speech.py.", _SCORES)
SPEECH_TAKE = _mask(
    "SPEECH_TAKE",
    "Fixed Audio2Face take (no TTS) both the candidate and the reference play. Unset: the package's talk.json.",
    _SCORES,
)
SPEECH_REFERENCE = _mask("SPEECH_REFERENCE", "Reference face under the assets directory.", _SCORES, default="splat-01")
SPEECH_SIZE = _mask("SPEECH_SIZE", "Viewer capture size for the speech check, in pixels.", _SCORES, default="512")
SPEECH_STRIDE = _mask("SPEECH_STRIDE", "Measure every Nth frame of the take.", _SCORES, default="2")
SPEECH_TIMEOUT_S = _mask(
    "SPEECH_TIMEOUT_S", "The editor stops a speech job that takes longer, in seconds.", _SCORES, default="900"
)
AGE_OLDER_YEARS = _mask(
    "AGE_OLDER_YEARS", "Flag a head that reads this many years older than its portrait.", _SCORES, default="7"
)
AGE_TIMEOUT_S = _mask("AGE_TIMEOUT_S", "Timeout of each curator age read, in seconds.", _SCORES, default="120")

# In the order declared above, which is the order of .env.example.
SETTINGS: tuple[Setting, ...] = tuple(value for value in list(globals().values()) if isinstance(value, Setting))
