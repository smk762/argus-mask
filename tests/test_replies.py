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
