"""What mask takes from argus-cortex 0.16: suite-wide peer URLs, the suite file, and the /health contract."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
import yaml
from argus_cortex.gpu import NullCoordinator
from argus_cortex.service import ServiceHealth
from fastapi.testclient import TestClient

from argus_mask import __version__, gpu
from argus_mask.config import (
    DEFAULT_DARKROOM_URL,
    AgeSettings,
    ConfigError,
    EditorSettings,
    PortraitSettings,
    Settings,
    SourceSettings,
)
from argus_mask.editor.api import EDITOR_API_VERSION
from argus_mask.models import MASK_VERSION, Health
from argus_mask.server.app import create_app
from tests.helpers import make_face

REPO = Path(__file__).resolve().parents[1]


# ---- peer URLs: mask's variable, then the suite-wide one, then the default -------------------------


def test_mask_s_own_variable_wins_over_the_suite_wide_one(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_CURATOR_URL", "http://suite-curator.test:8101")
    monkeypatch.setenv("ARGUS_OCR_URL", "http://suite-ocr.test:8134")
    monkeypatch.setenv("ARGUS_DARKROOM_URL", "http://suite-darkroom.test:8106")
    monkeypatch.setenv("ARGUS_MASK_CURATOR_URL", "http://own-curator.test:8101/")
    monkeypatch.setenv("ARGUS_MASK_OCR_URL", "http://own-ocr.test:8134")
    monkeypatch.setenv("ARGUS_MASK_DARKROOM_URL", "http://own-darkroom.test:8106/")
    portrait = PortraitSettings.from_env()
    assert (portrait.curator_url, portrait.ocr_url) == ("http://own-curator.test:8101", "http://own-ocr.test:8134")
    assert AgeSettings.from_env().curator_url == "http://own-curator.test:8101"
    assert SourceSettings.from_env().darkroom_url == "http://own-darkroom.test:8106"


def test_unset_falls_back_to_the_suite_wide_name_then_the_default(monkeypatch) -> None:
    for name in ("ARGUS_MASK_CURATOR_URL", "ARGUS_MASK_OCR_URL", "ARGUS_MASK_DARKROOM_URL"):
        monkeypatch.delenv(name, raising=False)
    portrait = PortraitSettings.from_env()
    assert (portrait.curator_url, portrait.ocr_url) == ("", "")  # still unset: the checks stay not_checked
    assert AgeSettings.from_env().curator_url == ""
    assert SourceSettings.from_env().darkroom_url == DEFAULT_DARKROOM_URL

    monkeypatch.setenv("ARGUS_MASK_CURATOR_URL", "  ")  # blank (compose's ${NAME:-}) is unset
    monkeypatch.setenv("ARGUS_CURATOR_URL", "http://suite-curator.test:8101")
    monkeypatch.setenv("ARGUS_OCR_URL", "http://suite-ocr.test:8134")
    monkeypatch.setenv("ARGUS_DARKROOM_URL", "http://suite-darkroom.test:8106")
    portrait = PortraitSettings.from_env()
    assert (portrait.curator_url, portrait.ocr_url) == ("http://suite-curator.test:8101", "http://suite-ocr.test:8134")
    assert AgeSettings.from_env().curator_url == "http://suite-curator.test:8101"
    assert SourceSettings.from_env().darkroom_url == "http://suite-darkroom.test:8106"


def test_off_turns_a_peer_off_for_mask_whatever_the_suite_says(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_CURATOR_URL", "http://suite-curator.test:8101")
    monkeypatch.setenv("ARGUS_MASK_CURATOR_URL", "off")
    assert PortraitSettings.from_env().curator_url == ""


@pytest.mark.parametrize("name", ["ARGUS_MASK_OCR_URL", "ARGUS_OCR_URL"])
def test_a_bad_peer_url_is_a_config_error_naming_the_variable_never_unset(monkeypatch, name) -> None:
    monkeypatch.delenv("ARGUS_MASK_OCR_URL", raising=False)
    monkeypatch.setenv(name, "made-up-user:made-up-word@ocr.test/api")
    with pytest.raises(ConfigError) as refused:
        PortraitSettings.from_env()
    assert name in str(refused.value) and "made-up" not in str(refused.value)


def test_the_plate_command_finds_darkroom_the_same_way(monkeypatch) -> None:
    from argus_mask.cli import _darkroom_url

    monkeypatch.delenv("ARGUS_MASK_DARKROOM_URL", raising=False)
    assert _darkroom_url("") == DEFAULT_DARKROOM_URL
    monkeypatch.setenv("ARGUS_DARKROOM_URL", "http://suite-darkroom.test:8106")
    assert _darkroom_url("") == "http://suite-darkroom.test:8106"
    monkeypatch.setenv("ARGUS_MASK_DARKROOM_URL", "http://own-darkroom.test:8106")
    assert _darkroom_url("") == "http://own-darkroom.test:8106"
    assert _darkroom_url("http://given.test:8106") == "http://given.test:8106"


# ---- the TTS endpoint: mask's own variable as written, else the suite's XTTS engine ----------------


def test_the_tts_variable_is_used_as_written_and_wins(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_XTTS_URL", "http://suite-xtts.test:8141")
    monkeypatch.setenv("ARGUS_MASK_TTS_URL", "wyoming://tts.test:10200")  # not http: never through peers
    assert Settings.from_env().tts_url == "wyoming://tts.test:10200"
    monkeypatch.setenv("ARGUS_MASK_TTS_URL", "http://tts.test:8034/synthesise/stream")
    assert Settings.from_env().tts_url == "http://tts.test:8034/synthesise/stream"


def test_an_unset_tts_falls_back_to_the_suite_s_xtts_stream(monkeypatch) -> None:
    monkeypatch.delenv("ARGUS_MASK_TTS_URL", raising=False)
    assert Settings.from_env().tts_url == ""
    monkeypatch.setenv("ARGUS_XTTS_URL", "http://suite-xtts.test:8141/")
    assert Settings.from_env().tts_url == "http://suite-xtts.test:8141/synthesise/stream"
    monkeypatch.setenv("ARGUS_MASK_TTS_URL", "off")
    assert Settings.from_env().tts_url == ""
    monkeypatch.delenv("ARGUS_MASK_TTS_URL")
    monkeypatch.setenv("ARGUS_XTTS_URL", "suite-xtts.test:8141")
    with pytest.raises(ConfigError, match="ARGUS_XTTS_URL"):
        Settings.from_env()


def test_more_tts_services_are_offered_beside_the_default_once_each(monkeypatch) -> None:
    """The editor offers voices from every TTS service it knows: ARGUS_MASK_TTS_SERVICES, then the suite's XTTS, then
    Grok (hosted by xAI, argus-echo#67), which is offered but never the default."""
    monkeypatch.setenv("ARGUS_MASK_TTS_URL", "http://miso.test:8034/synthesise/stream")
    monkeypatch.setenv(
        "ARGUS_MASK_TTS_SERVICES", " wyoming://piper.test:10200, ,http://miso.test:8034/synthesise/stream"
    )
    monkeypatch.setenv("ARGUS_XTTS_URL", "http://suite-xtts.test:8141")
    monkeypatch.setenv("ARGUS_GROK_URL", "http://suite-grok.test:8145")
    settings = Settings.from_env()
    assert settings.voice_services == (
        "http://miso.test:8034/synthesise/stream",
        "wyoming://piper.test:10200",
        "http://suite-xtts.test:8141/synthesise/stream",
        "http://suite-grok.test:8145/synthesise/stream",
    )
    monkeypatch.delenv("ARGUS_MASK_TTS_URL")
    monkeypatch.delenv("ARGUS_XTTS_URL")
    assert Settings.from_env().tts_url == ""  # Grok bills per character: never picked as the default
    monkeypatch.setenv("ARGUS_MASK_TTS_SERVICES", "piper.test:10200")  # a malformed one is refused, never skipped
    with pytest.raises(ConfigError, match="ARGUS_MASK_TTS_SERVICES"):
        Settings.from_env()


# ---- the suite file ---------------------------------------------------------------------------------


def test_the_broker_and_a_peer_are_read_from_the_suite_file_and_the_environment_wins(monkeypatch, tmp_path) -> None:
    suite = tmp_path / "suite.env"
    suite.write_text("ARGUS_GPU_BROKER_URL=http://127.0.0.1:9\nARGUS_CURATOR_URL=http://file-curator.test:8101\n")
    suite.chmod(0o600)
    monkeypatch.chdir(REPO)  # ./gpu-tenant.yaml
    assert isinstance(gpu.live_coordinator(), NullCoordinator)  # conftest: no suite file is read
    monkeypatch.setenv("ARGUS_ENV_FILE", str(suite))
    assert gpu.live_coordinator().name == "broker"
    assert PortraitSettings.from_env().curator_url == "http://file-curator.test:8101"
    monkeypatch.setenv("ARGUS_GPU_COORDINATOR", "none")
    monkeypatch.setenv("ARGUS_MASK_CURATOR_URL", "http://own-curator.test:8101")
    assert isinstance(gpu.live_coordinator(), NullCoordinator)
    assert PortraitSettings.from_env().curator_url == "http://own-curator.test:8101"


def test_a_broker_token_line_the_suite_file_skips_refuses_startup(monkeypatch, tmp_path) -> None:
    """Cortex warns about a line with no closing quote and sets the token to its text, quote included: mask would
    send the wrong token. It refuses, naming the line."""
    from argus_mask.config import ConfigError

    suite = tmp_path / "suite.env"
    suite.write_text('ARGUS_GPU_BROKER_URL=http://127.0.0.1:9\nexport ARGUS_GPU_BROKER_TOKEN="abc\n')
    suite.chmod(0o600)
    monkeypatch.chdir(REPO)
    monkeypatch.setenv("ARGUS_ENV_FILE", str(suite))
    monkeypatch.delenv("ARGUS_GPU_BROKER_TOKEN", raising=False)  # a developer's shell may export one
    with pytest.raises(ConfigError, match=rf"ARGUS_GPU_BROKER_TOKEN is set at {re.escape(str(suite))}:2"):
        gpu.live_coordinator()
    monkeypatch.setenv("ARGUS_GPU_BROKER_TOKEN", "from-the-environment")  # the environment wins: nothing is missing
    assert gpu.live_coordinator().name == "broker"
    monkeypatch.delenv("ARGUS_GPU_BROKER_TOKEN")
    suite.write_text("ARGUS_GPU_BROKER_URL=http://127.0.0.1:9\n")  # a broker with no token at all is cortex's call
    assert gpu.live_coordinator().name == "broker"


# ---- /health: cortex's ServiceHealth, with every field mask's own had ------------------------------


@pytest.fixture
def assets(tmp_path):
    make_face(tmp_path, "test-head")
    return tmp_path


def test_the_server_health_is_a_service_health_and_keeps_its_own_fields(assets, monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_PEER", "mask")
    with TestClient(create_app(Settings(assets_dir=assets, read_only=True))) as client:
        reply = client.get("/health")
        assert reply.status_code == 200
        body = reply.json()
        health = ServiceHealth.model_validate(body)
        assert (health.service, health.version, health.status) == ("argus-mask", __version__, "ok")
        assert health.wire == {"mask_version": MASK_VERSION} and health.read_only is True and health.peer == "mask"
        assert health.checks["driver"].ok and health.checks["driver"].required
        # Every field /health had before the contract, under the same name and shape.
        assert set(Health.model_fields) <= set(body)
        own = Health.model_validate(body)
        assert own.version == __version__ and own.read_only is True
        assert own.driver.model_dump() == {"name": "energy", "model": None, "available": True, "reason": None}
        assert (own.fps, own.faces, own.live, own.screens, own.aliases) == (30, 1, [], {}, {})
        assert "free_vram_mb" in body
        assert client.get("/health?checks=0").json()["checks"] == {}


def test_a_driver_that_is_down_is_degraded_and_still_200(assets) -> None:
    app = create_app(Settings(assets_dir=assets, driver="a2f", a2f_url="http://127.0.0.1:9"))
    with TestClient(app) as client:
        reply = client.get("/health")
        assert reply.status_code == 200
        health = ServiceHealth.model_validate(reply.json())
        assert health.status == "degraded" and health.checks["driver"].ok is False
        assert health.checks["driver"].detail is None  # why is in driver.reason, as before
        assert reply.json()["driver"]["available"] is False and "does not answer" in reply.json()["driver"]["reason"]


def test_the_editor_health_is_a_service_health_and_keeps_its_own_fields(tmp_path) -> None:
    from argus_mask.editor.app import create_editor_app

    editor = EditorSettings(blender=str(tmp_path / "no-blender"))
    with TestClient(create_editor_app(Settings(assets_dir=tmp_path, read_only=True), editor)) as client:
        reply = client.get("/health")
        assert reply.status_code == 200  # an editor that cannot build still answers
        body = reply.json()
        health = ServiceHealth.model_validate(body)
        assert (health.service, health.version, health.status) == ("argus-mask", __version__, "ok")
        assert health.capabilities == ("editor",)
        assert health.wire == {"mask_version": MASK_VERSION, "editor_api": EDITOR_API_VERSION}
        assert body["version"] == __version__ and body["read_only"] is True
        assert body["ready"] is False and "Blender not found" in body["reason"] and body["building"] is False


# ---- compose: the labels argus-iris's directory reads ----------------------------------------------


def test_compose_labels_the_server_and_the_audio2face_server() -> None:
    """Both are suite peers: each /health is a ServiceHealth (a2f's: tests/test_a2f_health.py)."""
    services = yaml.safe_load((REPO / "compose.yaml").read_text())["services"]
    for name, port in (("mask", "8109"), ("a2f", "8112")):
        assert services[name]["labels"] == {
            "argus.peer": name,
            "argus.service": "argus-mask",
            "argus.health": "/health",
            "argus.port": port,
        }
        assert services[name]["environment"]["ARGUS_PEER"] == name
    assert set(services) == {"mask", "a2f"}  # a new service decides whether it is a peer


def test_compose_mounts_the_suite_directory_where_cortex_reads_it() -> None:
    """#219: the directory /etc/argus read-only, and the argus group, so the root-owned 640 file reads whatever user
    the image runs as. The legacy GPU variables are gone: the broker URL alone selects the broker."""
    from argus_cortex import settings

    mask = yaml.safe_load((REPO / "compose.yaml").read_text())["services"]["mask"]
    directory = str(Path(settings.SYSTEM_SUITE_FILE).parent)
    assert f"{directory}:{directory}:ro" in mask["volumes"]
    assert [str(g) for g in mask["group_add"]] == [str(settings.SUITE_GID)]
    legacy = {"ARGUS_GPU_COORDINATOR", "ARGUS_GPU_BROKER_FALLBACK", "ARGUS_GPU_TENANT_MANIFEST"}
    assert not legacy & _compose_names(mask["environment"])
    from argus_mask.declared import SETTINGS

    assert not legacy & {name for s in SETTINGS for name in (s.name, *s.aliases)}  # what .env.example lists
    assert not legacy & _env_file_names((REPO / ".env.example").read_text())


def _compose_names(environment: dict | list) -> set[str]:
    """The variables a compose service sets: its ``environment`` as a mapping or as a list of ``KEY=value``."""
    if isinstance(environment, dict):
        return set(environment)
    return {str(entry).split("=", 1)[0].strip() for entry in environment}


def _env_file_names(text: str) -> set[str]:
    """The variables an env file assigns, on any line (the first included), ``export`` or not; comments are not."""
    names = set()
    for line in text.splitlines():
        line = line.strip().removeprefix("export ").strip()
        if line and not line.startswith("#") and "=" in line:
            names.add(line.split("=", 1)[0].strip())
    return names


@pytest.mark.parametrize(
    ("environment", "text"),
    [
        ({"ARGUS_GPU_COORDINATOR": "1"}, ""),
        (["ARGUS_PEER=mask", "ARGUS_GPU_COORDINATOR=1"], ""),  # compose's list form
        (["ARGUS_GPU_COORDINATOR"], ""),  # a bare name passes the host's value through
        ({}, "ARGUS_GPU_COORDINATOR=1\n# more\n"),  # the env file's first line
        ({}, "# x\nexport ARGUS_GPU_COORDINATOR = 1\n"),
    ],
)
def test_the_legacy_variable_check_sees_every_spelling(environment: dict | list, text: str) -> None:
    assert "ARGUS_GPU_COORDINATOR" in _compose_names(environment) | _env_file_names(text)
    assert "ARGUS_GPU_COORDINATOR" not in _env_file_names("# ARGUS_GPU_COORDINATOR=1 is gone\n")


def _skips_yaml(source: str) -> bool:
    """Whether *source* calls ``importorskip`` for ``yaml`` (positionally or by keyword)."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        if name != "importorskip":
            continue
        if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "yaml":
            return True
        if any(
            kw.arg in {"modname", "name"} and isinstance(kw.value, ast.Constant) and kw.value.value == "yaml"
            for kw in node.keywords
        ):
            return True
    return False


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ('pytest.importorskip("yaml")', True),
        ("pytest.importorskip(modname='yaml')", True),
        ('importorskip(name="yaml")', True),
        ('pytest.importorskip("numpy")', False),
        ('# pytest.importorskip("yaml")', False),
    ],
)
def test_yaml_skip_guard_catches_positional_and_keyword_forms(code: str, expected: bool) -> None:
    assert _skips_yaml(code) is expected


def test_no_test_skips_for_want_of_yaml() -> None:
    """PyYAML comes with argus-cortex[yaml], which mask requires: a test that skips without it (the compose
    contract checks, say) would report green while checking nothing, so none may."""
    tests = REPO.joinpath("tests")
    skipping = [
        str(p.relative_to(tests)) for p in sorted(tests.rglob("*.py")) if _skips_yaml(p.read_text(encoding="utf-8"))
    ]
    assert skipping == [], f"import yaml instead in {skipping}"


def test_the_050_changelog_agrees_gpu_coordinator_left_env_example() -> None:
    """0.5.0 used to say both that ARGUS_GPU_COORDINATOR left .env.example and that the file kept it."""
    text = REPO.joinpath("CHANGELOG.md").read_text(encoding="utf-8")
    start = text.index("## [0.5.0]")
    end = text.index("## [0.4.0]")
    section = text[start:end]
    assert "It keeps" not in section
    assert "drops `ARGUS_GPU_BROKER_FALLBACK` and `ARGUS_GPU_COORDINATOR`" in section
