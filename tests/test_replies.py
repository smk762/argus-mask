"""Unit tests for Reply strictness and EditorSettings origin parsing."""

from __future__ import annotations

import pytest

from argus_mask.config import ConfigError, EditorSettings
from argus_mask.editor.replies import Reply


def test_reply_subclass_strict_override_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    class StrictChild(Reply):
        strict = True
        name: str

    class LooseChild(Reply):
        strict = False
        name: str

    monkeypatch.setattr(Reply, "strict", False)
    with pytest.raises(ValueError, match=r"StrictChild does not list \['extra_field'\]"):
        StrictChild.model_validate({"name": "a", "extra_field": 1})

    monkeypatch.setattr(Reply, "strict", True)
    assert LooseChild.model_validate({"name": "a", "extra_field": 1}).model_dump() == {"name": "a", "extra_field": 1}


def test_malformed_ipv6_origin_raises_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGUS_MASK_EDITOR_UI_ORIGINS", "http://[::1")
    with pytest.raises(ConfigError, match="ARGUS_MASK_EDITOR_UI_ORIGINS"):
        EditorSettings.from_env()
