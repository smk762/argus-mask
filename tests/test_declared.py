"""The declared settings (cortex ADR-0010): what the package reads, and what compose hands it."""

import re
from pathlib import Path

import pytest
import yaml

from argus_mask import declared
from argus_mask.config import (
    AgeSettings,
    ConfigError,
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

ROOT = Path(__file__).resolve().parents[1]
NAMES = {s.name for s in declared.SETTINGS}


@pytest.fixture(autouse=True)
def _unset(monkeypatch):
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


def test_every_mask_variable_the_package_names_is_declared() -> None:
    """A read, a message or a docstring that names an ARGUS_MASK_* variable .env.example does not list."""
    named = {
        name
        for path in (ROOT / "src" / "argus_mask").rglob("*.py")
        for name in re.findall(r"\bARGUS_MASK_[A-Z0-9_]*[A-Z0-9]\b", path.read_text(encoding="utf-8"))
    }
    assert named and named <= NAMES, named - NAMES


def test_the_editor_service_example_names_only_declared_variables() -> None:
    text = (ROOT / "deploy" / "editor.env.example").read_text(encoding="utf-8")
    named = set(re.findall(r"^#? ?([A-Z][A-Z0-9_]+)=", text, re.MULTILINE))
    assert "ARGUS_MASK_TTS_URL" in named
    assert named - {"EDITOR_ARGS"} <= NAMES  # EDITOR_ARGS: the systemd unit's own


@pytest.mark.parametrize(
    "cls",
    [
        Settings,
        AgeSettings,
        EditorSettings,
        LamSettings,
        LikenessSettings,
        PortraitSettings,
        RestSettings,
        SourceSettings,
        SpeechSettings,
        TurnsSettings,
    ],
)
@pytest.mark.parametrize("blank", [False, True])
def test_the_declared_defaults_are_the_settings_own(cls, blank, monkeypatch) -> None:
    """Unset or blank, each value is the dataclass's default; the paths looked up on this machine aside."""
    if blank:
        for name in NAMES:
            monkeypatch.setenv(name, " ")
    found, default = cls.from_env(), cls()
    looked_up = {"script", "take", "landmarker", "dinov2"}
    for name in set(cls.__dataclass_fields__) - looked_up:
        assert getattr(found, name) == getattr(default, name), name


def _expand(value: str, env: dict[str, str]) -> str:
    """Compose's ``${NAME:-default}``, nested defaults included."""
    inner = re.compile(r"\$\{([A-Z0-9_]+):-([^${}]*)\}")
    while inner.search(value):
        value = inner.sub(lambda m: env.get(m[1]) or m[2], value)
    assert "${" not in value, value
    return value


def _compose_settings(env: dict[str, str], monkeypatch) -> Settings:
    mask = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]["mask"]
    for name, value in mask["environment"].items():
        if name in NAMES:
            monkeypatch.setenv(name, _expand(value, env))
    return Settings.from_env()


SET = {
    "DRIVER": "a2f",
    "A2F_URL": "http://a2f.test:8112",
    "A2F_TOKEN": "made-up",
    "FPS": "60",
    "CORS_ORIGINS": "https://mask.test",
    "TRUSTED_HOSTS": "screen",
    "READ_ONLY": "1",
    "TTS_URL": "http://tts.test/synthesise/stream",
    "TTS_VOICE": "someone",
}


@pytest.mark.parametrize("prefix", ["", "ARGUS_MASK_"])
def test_compose_still_takes_the_old_names_from_env(prefix, monkeypatch) -> None:
    """A .env from before mask's own names keeps its guards: read-only, origins, hosts and the a2f token."""
    cfg = _compose_settings({prefix + name: value for name, value in SET.items()}, monkeypatch)
    assert cfg.read_only is True
    assert (cfg.cors_origins, cfg.trusted_hosts) == (("https://mask.test",), ("screen",))
    assert (cfg.driver, cfg.a2f_url, cfg.a2f_token) == ("a2f", "http://a2f.test:8112", "made-up")
    assert (cfg.fps, cfg.tts_url, cfg.tts_voice) == (60, SET["TTS_URL"], "someone")


def test_compose_prefers_masks_own_name(monkeypatch) -> None:
    cfg = _compose_settings({"READ_ONLY": "0", "ARGUS_MASK_READ_ONLY": "1"}, monkeypatch)
    assert cfg.read_only is True


def test_compose_leaves_an_unset_guard_to_the_suite_file(tmp_path, monkeypatch) -> None:
    suite = tmp_path / "suite.env"
    suite.write_text("ARGUS_MASK_READ_ONLY=1\n", encoding="utf-8")
    suite.chmod(0o600)
    monkeypatch.setenv("ARGUS_ENV_FILE", str(suite))
    assert _compose_settings({}, monkeypatch).read_only is True


def test_compose_passes_every_server_setting_on() -> None:
    """What .env.example lists for the server reaches it from .env, or its help says otherwise."""
    services = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]
    first_compose = next(i for i, s in enumerate(declared.SETTINGS) if s.section == declared.COMPOSE)
    server = {s.name for s in declared.SETTINGS[:first_compose]}
    assert server - set(services["mask"]["environment"]) == {"ARGUS_MASK_ASSETS_DIR", "ARGUS_MASK_VOICES_DIR"}
    used = _named_in(services)
    assert {s.name for s in declared.SETTINGS if s.section == declared.COMPOSE} <= used


def _named_in(node: object) -> set[str]:
    """Every ``${NAME:-`` in the values under *node*: what compose fills in, not what a comment in the file says."""
    if isinstance(node, dict):
        return set().union(*map(_named_in, node.values()))
    if isinstance(node, list):
        return set().union(*map(_named_in, node))
    return set(re.findall(r"\$\{([A-Z0-9_]+):-", str(node)))


def test_a_setting_only_a_comment_names_is_not_one_compose_uses() -> None:
    compose = "services:\n  mask:\n    # ${COMMENTED:-x}\n    ports: ['${PUBLISH:-1}:1']\n    environment: {A: '${B:-${C:-}}'}\n"
    assert _named_in(yaml.safe_load(compose)) == {"PUBLISH", "B", "C"}


def test_a_number_that_is_not_one_is_refused_by_name(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_MASK_LAM_CACHE", "lots")
    with pytest.raises(ConfigError, match="ARGUS_MASK_LAM_CACHE 'lots' is not a number"):
        LamSettings.from_env()


@pytest.mark.parametrize(("value", "allowed"), [("1", True), ("true", False), ("0", False), ("", False)])
def test_only_a_1_lets_the_a2f_token_go_in_clear(value, allowed, monkeypatch) -> None:
    from argus_mask.drivers.a2f import A2FDriver

    monkeypatch.setenv("ARGUS_MASK_A2F_INSECURE_TOKEN", value)
    assert (A2FDriver("http://a2f.test:8112", "made-up")._cleartext_token() is None) is allowed
