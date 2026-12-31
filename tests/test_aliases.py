"""Face aliases: a stable name (a persona's "holly") pointing at whichever face the editor chose."""

from __future__ import annotations

import json
import os
import shutil

import pytest
from starlette.testclient import TestClient

from argus_mask.config import EditorSettings, Settings
from argus_mask.faces import ALIASES_NAME, AliasError, Aliases, FaceStore
from argus_mask.server.app import create_app
from tests.helpers import make_face, tone
from tests.test_push import wav
from tests.test_server import HELLO, _screens, drain


@pytest.fixture
def assets(tmp_path):
    make_face(tmp_path, "test-head")
    make_face(tmp_path, "other-head")
    make_face(tmp_path, "anonymous", provenance=None)  # not served: no provenance
    return tmp_path


def write(assets, entries: dict) -> None:
    (assets / ALIASES_NAME).write_text(json.dumps({"aliases": entries}))


# ---- the store ------------------------------------------------------------------------------------


def test_an_alias_resolves_to_its_face(assets) -> None:
    aliases = Aliases(FaceStore(assets))
    assert aliases.all() == {} and aliases.resolve("holly") == "holly"
    aliases.set("holly", "test-head")
    assert json.loads((assets / ALIASES_NAME).read_text()) == {"aliases": {"holly": "test-head"}}
    assert aliases.resolve("holly") == "test-head" and aliases.resolve("test-head") == "test-head"
    aliases.set("holly", "other-head")  # repointed
    assert aliases.all() == {"holly": "other-head"}
    assert aliases.remove("holly") and not aliases.remove("holly") and aliases.all() == {}


@pytest.mark.parametrize(
    ("name", "target", "why"),
    [
        ("test-head", "other-head", "is a face"),  # never shadows a face
        ("holly", "nobody", "not a face this server serves"),
        ("holly", "anonymous", "not a face this server serves"),  # a refused face is not a target
        ("Holly!", "test-head", "not a face id"),
        ("../x", "test-head", "not a face id"),
    ],
)
def test_an_unsound_alias_is_refused(assets, name, target, why) -> None:
    with pytest.raises(AliasError, match=why):
        Aliases(FaceStore(assets)).set(name, target)


def test_no_chains(assets) -> None:
    aliases = Aliases(FaceStore(assets))
    aliases.set("holly", "test-head")
    with pytest.raises(AliasError, match="itself an alias"):
        aliases.set("kiosk", "holly")
    aliases.set("kiosk", "test-head")
    # holly may not become a chain's target by being pointed at: nothing points at an alias
    write(assets, {"holly": "test-head", "kiosk": "holly"})
    assert aliases.all() == {"holly": "test-head"} and "kiosk" in aliases.problems()


def test_a_hand_edited_file_is_read_again_and_its_bad_entries_ignored(assets) -> None:
    aliases = Aliases(FaceStore(assets))
    write(assets, {"holly": "test-head"})
    assert aliases.resolve("holly") == "test-head"
    write(assets, {"holly": "other-head", "test-head": "other-head", "ghost": "nobody"})
    stat = (assets / ALIASES_NAME).stat()
    os.utime(assets / ALIASES_NAME, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert aliases.all() == {"holly": "other-head"}
    assert set(aliases.problems()) == {"test-head", "ghost"}
    stat = (assets / ALIASES_NAME).stat()
    (assets / ALIASES_NAME).write_text("not json")
    os.utime(assets / ALIASES_NAME, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000))  # newer, whatever the tick
    assert aliases.all() == {}


def test_a_name_or_target_that_is_a_path_is_never_looked_up_on_disk(assets, monkeypatch) -> None:
    """The file's names and targets are whatever someone wrote there: one that is a path out of the assets root is
    an entry to ignore, not a place to look for a directory."""
    from pathlib import Path  # noqa: PLC0415

    outside = assets.parent / f"{assets.name}-outside"
    outside.mkdir()
    out = f"../{outside.name}"
    write(assets, {"holly": out, out: "test-head", "kiosk": "test-head"})
    asked: list[Path] = []
    real = Path.is_dir

    def is_dir(self: Path, **kwargs: object) -> bool:
        asked.append(self)
        return real(self, **kwargs)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    aliases = Aliases(FaceStore(assets))
    assert aliases.all() == {"kiosk": "test-head"}
    assert aliases.problems() == {
        "holly": f"{out!r} is itself an alias: point at a face",
        out: f"{out!r} is not a face id",
    }
    assert aliases.resolve(out) == out and aliases.resolve("holly") == "holly"
    assert not [p for p in asked if ".." in p.parts], asked


def test_aliases_follow_a_renamed_face_and_hold_a_deleted_one(assets) -> None:
    aliases = Aliases(FaceStore(assets))
    aliases.set("holly", "test-head")
    assert aliases.pointing_at("test-head") == ["holly"]
    aliases.repoint("test-head", "new-head")  # the editor's rename does this after moving the face
    assert aliases.raw() == {"holly": "new-head"}
    aliases.repoint("new-head", None)
    assert aliases.raw() == {}


def test_aliases_still_resolve_after_a_face_takes_an_alias_name(assets) -> None:
    """Renaming test-head to holly: the holly alias is now a face's name and goes; kiosk follows to holly."""
    aliases = Aliases(FaceStore(assets))
    aliases.set("holly", "test-head")
    aliases.set("kiosk", "test-head")
    shutil.rmtree(assets / "test-head")  # the editor's rename: the face, its manifest rewritten, under the new name
    make_face(assets, "holly")
    aliases.repoint("test-head", "holly")
    assert aliases.raw() == {"kiosk": "holly"} and aliases.all() == {"kiosk": "holly"}
    # A stale entry named after a face is ignored, and does not make that face's name an alias
    write(assets, {"holly": "other-head", "kiosk": "holly"})
    assert aliases.resolve("kiosk") == "holly" and set(aliases.problems()) == {"holly"}
    aliases.set("screen", "holly")
    assert aliases.resolve("screen") == "holly"


# ---- the server -----------------------------------------------------------------------------------


@pytest.fixture
def client(assets):
    write(assets, {"holly": "test-head"})
    with TestClient(create_app(Settings(assets_dir=assets))) as c:
        yield c


def test_the_server_serves_a_face_by_its_alias(client) -> None:
    assert client.get("/aliases").json() == {"holly": "test-head"}
    assert client.get("/health").json()["aliases"] == {"holly": "test-head"}
    assert client.get("/face/holly").json()["id"] == "test-head"
    assert client.get("/face/holly/model").content == client.get("/face/test-head/model").content
    assert [f["id"] for f in client.get("/faces").json()] == ["other-head", "test-head"]  # /faces is unchanged
    assert client.get("/face/kiosk").status_code == 404


def test_a_viewer_and_a_source_meet_on_the_alias(client) -> None:
    with client.websocket_connect("/session/holly/view") as viewer:
        viewer.send_text(json.dumps({"type": "status", "audio": True, "display": "hld", "kiosk": True}))
        assert len(_screens(client, "holly", want=None, tries=1) or _screens(client, "holly", tries=100)) == 1
        done = client.post("/push", params={"face": "holly", "require_screen": True}, content=wav(tone(0.5)))
        assert done.status_code == 200, done.text
        notes, _ = drain(viewer)
        # the header names the face itself, so a page that loaded another (the alias was repointed) reloads
        assert notes[0]["type"] == "header" and notes[0]["face_id"] == "test-head"
        with client.websocket_connect("/session/holly/source") as source:
            source.send_text(HELLO)
            assert json.loads(source.receive_text())["type"] == "ready"
            source.send_bytes(tone(0.2).astype("<f4").tobytes())
            source.send_text(json.dumps({"type": "end"}))
            assert json.loads(source.receive_text())["type"] == "done"
        assert drain(viewer)[0][0]["face_id"] == "test-head"


def test_an_alias_and_its_face_id_are_one_face_for_one_source(client) -> None:
    with client.websocket_connect("/session/holly/source") as source:
        source.send_text(HELLO)
        assert json.loads(source.receive_text())["type"] == "ready"
        busy = client.post("/push", params={"face": "test-head"}, content=wav(tone(0.2)))
        assert busy.status_code == 409 and "already has a source" in busy.json()["detail"]
        with client.websocket_connect("/session/test-head/source") as second:
            assert json.loads(second.receive_text())["detail"] == "face 'test-head' already has a source"
        source.send_text(json.dumps({"type": "end"}))
        assert json.loads(source.receive_text())["type"] == "done"
    assert client.post("/push", params={"face": "test-head"}, content=wav(tone(0.2))).status_code == 200
    with client.websocket_connect("/session/test-head/source") as source:
        source.send_text(HELLO)
        assert json.loads(source.receive_text())["type"] == "ready"
        assert client.post("/push", params={"face": "holly"}, content=wav(tone(0.2))).status_code == 409
        source.send_text(json.dumps({"type": "end"}))
        assert json.loads(source.receive_text())["type"] == "done"


def test_a_repointed_alias_streams_the_new_face(client, assets) -> None:
    with client.websocket_connect("/session/holly/view") as viewer:
        write(assets, {"holly": "other-head"})
        stat = (assets / ALIASES_NAME).stat()
        os.utime(assets / ALIASES_NAME, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        assert client.post("/push", params={"face": "holly"}, content=wav(tone(0.3))).status_code == 200
        assert drain(viewer)[0][0]["face_id"] == "other-head"  # the same socket: no reconnect needed
    assert client.get("/face/holly").json()["id"] == "other-head"


def test_a_broken_alias_is_no_face(client, assets) -> None:
    write(assets, {"holly": "anonymous"})
    assert client.get("/face/holly").status_code == 404
    assert client.post("/push", params={"face": "holly"}, content=wav(tone(0.3))).status_code == 404
    with client.websocket_connect("/session/holly/view") as viewer:
        assert json.loads(viewer.receive_text())["type"] == "error"


# ---- the editor -----------------------------------------------------------------------------------


@pytest.fixture
def editor(assets, tmp_path_factory):
    from argus_mask.editor.app import create_editor_app  # noqa: PLC0415

    work = tmp_path_factory.mktemp("editor")
    ed = EditorSettings(voices_dir=work / "voices", recordings_dir=work / "rec")
    with TestClient(create_editor_app(Settings(assets_dir=assets), ed)) as c:
        yield c


def test_the_editor_sets_repoints_and_removes_aliases(editor, assets) -> None:
    assert editor.get("/aliases").json() == {"aliases": {}, "problems": {}}
    assert editor.put("/aliases/holly", json={"face": "test-head"}).json() == {"alias": "holly", "face": "test-head"}
    assert editor.put("/aliases/holly", json={"face": "other-head"}).status_code == 200
    assert editor.get("/aliases").json()["aliases"] == {"holly": "other-head"}
    # no face may take an alias's name: it would hide the alias
    taken = editor.post("/saved/test-head/rename", json={"id": "holly"})
    assert taken.status_code == 409 and "is an alias" in taken.json()["detail"]
    assert editor.post("/export/holly").status_code == 409
    shadow = editor.put("/aliases/test-head", json={"face": "other-head"})
    assert shadow.status_code == 422 and "is a face" in shadow.json()["detail"]
    assert editor.put("/aliases/kiosk", json={"face": "nobody"}).status_code == 422
    assert editor.put("/aliases/kiosk", json={"face": "../etc"}).status_code == 422
    # a face an alias points at is not deleted from under it
    held = editor.delete("/saved/other-head")
    assert held.status_code == 409 and "holly points at other-head" in held.json()["detail"]
    # another site may not repoint a kiosk's face
    evil = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
    assert editor.put("/aliases/holly", json={"face": "test-head"}, headers=evil).status_code == 403
    assert editor.delete("/aliases/holly", headers=evil).status_code == 403
    assert editor.get("/aliases").json()["aliases"] == {"holly": "other-head"}  # refused, and nothing changed
    assert editor.delete("/aliases/holly").json() == {"removed": "holly"}
    assert editor.delete("/aliases/holly").status_code == 404
    assert json.loads((assets / ALIASES_NAME).read_text()) == {"aliases": {}}


def test_the_screen_dialog_takes_an_alias(editor, assets) -> None:
    write(assets, {"holly": "test-head"})
    out = editor.get("/screen/holly").json()
    assert out["exported"] and out["alias_of"] == "test-head" and out["face"] == "holly"


def test_malformed_aliases_file_is_not_overwritten_and_transient_read_error_is_not_cached(
    editor, assets, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed aliases.json must refuse mutations without wiping the file, and a transient OSError must not stick."""
    from pathlib import Path  # noqa: PLC0415

    broken = '{"aliases": {"holly": "test-head",}}'
    path = assets / ALIASES_NAME
    path.write_text(broken, encoding="utf-8")

    aliases = Aliases(FaceStore(assets))
    with pytest.raises(AliasError, match="not valid JSON"):
        aliases.set("kiosk", "other-head")
    with pytest.raises(AliasError, match="not valid JSON"):
        aliases.remove("holly")
    with pytest.raises(AliasError, match="not valid JSON"):
        aliases.repoint("test-head", "other-head")
    assert editor.put("/aliases/kiosk", json={"face": "other-head"}).status_code == 422
    assert path.read_text(encoding="utf-8") == broken

    write(assets, {"holly": "test-head"})
    aliases = Aliases(FaceStore(assets))
    real_read_text = Path.read_text
    calls = 0

    def flaky_read_text(self: Path, *args: object, **kwargs: object) -> str:
        nonlocal calls
        if self == path and calls == 0:
            calls += 1
            raise OSError("transient EIO")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read_text)
    assert aliases.raw() == {}
    assert aliases.raw() == {"holly": "test-head"}


def test_non_utf8_aliases_file_is_an_empty_cached_read_and_refuses_mutations(
    editor, assets, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-UTF-8 aliases.json must not crash every alias read, and a mutation must raise AliasError, not wipe it.

    The bytes are what an editor saved in another encoding. ``read_text(encoding='utf-8')`` raises
    ``UnicodeDecodeError`` (a ``ValueError``, not an ``OSError``), so a handler that only catches ``OSError`` lets it
    out of ``raw`` and ``_read_strict``.
    """
    from pathlib import Path  # noqa: PLC0415

    path = assets / ALIASES_NAME
    raw_bytes = b"\xff\xfe{\x00"  # not UTF-8: a UTF-16 BOM and a truncated object
    path.write_bytes(raw_bytes)

    reads = 0
    real_read_text = Path.read_text

    def counting_read_text(self: Path, *args: object, **kwargs: object) -> str:
        nonlocal reads
        if self == path:
            reads += 1
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)

    # GET /aliases reads through raw() (all and problems). A decode error is an empty set, cached, not a 500.
    listed = editor.get("/aliases")
    assert listed.status_code == 200
    assert listed.json() == {"aliases": {}, "problems": {}}
    assert reads == 1  # problems() hits the cache; the bad byte is not re-read, and not re-raised, on every request
    assert editor.get("/aliases").status_code == 200 and reads == 1

    refused = editor.put("/aliases/kiosk", json={"face": "other-head"})
    assert refused.status_code == 422 and "leaving it untouched" in refused.json()["detail"]
    assert path.read_bytes() == raw_bytes

    aliases = Aliases(FaceStore(assets))
    with pytest.raises(AliasError, match="leaving it untouched"):
        aliases.set("kiosk", "other-head")
    with pytest.raises(AliasError, match="leaving it untouched"):
        aliases.remove("holly")
    with pytest.raises(AliasError, match="leaving it untouched"):
        aliases.repoint("test-head", "other-head")
    assert path.read_bytes() == raw_bytes
