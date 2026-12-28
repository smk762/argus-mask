"""Consent records (argus-mask#26): the record, its check, the store, revocation, and where mask enforces them.

Synthetic fixtures only: the release is a hash of nothing, the subject a placeholder name, the voice a tone.
"""

from __future__ import annotations

import contextlib
import json
import threading
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from argus_cortex import consent as cortex_consent
from pydantic import ValidationError
from starlette.testclient import TestClient
from typer.testing import CliRunner

from argus_mask import client
from argus_mask.cli import app as cli
from argus_mask.config import Settings
from argus_mask.consent import (
    ConsentError,
    ConsentStore,
    Outstanding,
    Revocation,
    consent_holds,
    consent_matches,
    consent_valid,
    finish,
    outstanding,
    uses_of,
    utc_today,
    voice_disclosed,
    voice_of,
    voice_refusal,
    withdraw,
)
from argus_mask.faces import FaceError, FaceStore
from argus_mask.models import FACE_DISCLOSURE, VOICE_DISCLOSURE, AudioFormat, Generator, Provenance, StreamHeader
from argus_mask.server.app import create_app
from argus_mask.take import line
from tests.helpers import RELEASE, consent_record, make_face, tone, write_consent

AT = datetime(2026, 6, 1, 12, tzinfo=UTC)
CONSENTED = Provenance(
    kind="consented", source="a capture session", license="per the release", subject="A. Person", release_sha256=RELEASE
)


def at(day: str) -> datetime:
    return datetime.fromisoformat(f"{day}T12:00:00+00:00")


# ── the record ────────────────────────────────────────────────────────────────


# The record is cortex's (argus_cortex.consent); cortex tests its own checks. These check that mask uses it, the
# refusals the 0.5.0 review added, and mask's own rules for the records it writes.


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"face": False, "voice": False, "deliveries": []}, "the face, the voice or both"),
        ({"expires_on": "2026-01-10"}, "expires after the day it was signed"),
        ({"age_check": {"checked_by": "   ", "checked_on": "2026-01-10"}}, "names who did it"),
        ({"id_scan": "…"}, "Extra inputs"),  # never the ID, nor any field nobody defined
    ],
)
def test_the_record_is_cortexs(over, why) -> None:
    with pytest.raises(ValidationError, match=why):
        consent_record(**over)
    assert type(consent_record()) is cortex_consent.ConsentRecord


def test_a_revocation_before_the_signing_is_refused(tmp_path) -> None:
    write_consent(tmp_path)
    early = Revocation(requested_on="2026-01-09", effective_on="2026-01-09", by="B")
    with pytest.raises(ConsentError, match="requested on or after the day the release was signed"):
        ConsentStore(tmp_path).revoke(RELEASE, early)
    assert ConsentStore(tmp_path).get(RELEASE).revocation is None


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"deliveries": ["Warm"]}, "not a delivery name"),
        ({"deliveries": ["warm voice"]}, "not a delivery name"),
        ({"subject": "A" * 121}, "subject"),
        ({"notes": "x" * 2001}, "notes"),
    ],
)
def test_mask_writes_only_records_its_voices_can_use(tmp_path, over, why) -> None:
    with pytest.raises(ConsentError, match=why):
        ConsentStore(tmp_path).create(consent_record(**over))
    assert not (tmp_path / ".consent" / f"{RELEASE}.json").exists()


def test_a_record_writes_its_uses_in_one_order() -> None:
    record = consent_record(uses=["video", "avatar", "video"])
    assert json.loads(record.model_dump_json())["uses"] == ["avatar", "video"] and uses_of(record) == [
        "avatar",
        "video",
    ]


# ── consent_valid: the order of the checks, and their words ────────────────────


@pytest.mark.parametrize(
    ("over", "kwargs", "reason"),
    [
        ({"revocation": Revocation(requested_on="2026-05-01", effective_on="2026-05-15", by="B")}, {}, "revoked"),
        (
            {"signed_on": "2026-07-01", "age_check": {"checked_by": "B", "checked_on": "2026-07-01"}},
            {},
            "not-yet-signed",
        ),
        ({"expires_on": "2026-06-01"}, {}, "expired"),  # the first day it no longer holds
        ({"face": False, "reference_images": []}, {}, "likeness-not-covered"),
        ({}, {"use": "training"}, "use-not-covered"),
        ({}, {"likeness": "voice", "delivery": "serious"}, "delivery-not-covered"),
        # Revoked and out of scope at once: revoked wins, every consumer says the same.
        (
            {"revocation": Revocation(requested_on="2026-05-01", effective_on="2026-05-01", by="B")},
            {"use": "training"},
            "revoked",
        ),
    ],
)
def test_consent_valid_refuses_in_a_fixed_order(over, kwargs, reason) -> None:
    verdict = consent_valid(consent_record(**over), **({"use": "avatar", "likeness": "face", "at": AT} | kwargs))
    assert not verdict.ok and verdict.reason == reason and verdict.detail


def test_consent_valid_allows_what_the_record_covers_and_reads_no_clock() -> None:
    record = consent_record()
    assert consent_valid(record, use="avatar", likeness="face", at=AT).ok
    assert consent_valid(record, use="video", likeness="voice", at=AT, delivery="warm").ok
    # Whether it holds at all, whatever the use (making a voice, Try): cortex always names a use, so mask asks for one
    # the record lists.
    assert consent_holds(record, likeness="voice", at=AT, delivery="neutral").ok
    assert consent_holds(consent_record(uses=["training"]), likeness="face", at=AT).ok
    assert consent_holds(record, likeness="voice", at=AT, delivery="serious").reason == "delivery-not-covered"
    # A revocation that takes effect later: the record holds until that day.
    later = consent_record(revocation=Revocation(requested_on="2026-05-01", effective_on="2026-06-02", by="B"))
    assert consent_valid(later, use="avatar", likeness="face", at=AT).ok
    assert consent_valid(later, use="avatar", likeness="face", at=at("2026-06-02")).reason == "revoked"
    with pytest.raises(ValueError, match="aware"):
        consent_valid(record, use="avatar", likeness="face", at=datetime(2026, 6, 1))  # noqa: DTZ001
    with pytest.raises(ValueError, match="delivery"):
        consent_valid(record, use="avatar", likeness="voice", at=AT)


def test_a_record_matches_a_face_by_release_and_subject() -> None:
    record = consent_record()
    assert consent_matches(record, CONSENTED)
    # The subject as the release names them: spaces at the ends aside, exactly (cortex's rule, the one curator uses).
    assert consent_matches(record, CONSENTED.model_copy(update={"subject": "  A. Person "}))
    assert not consent_matches(record, CONSENTED.model_copy(update={"subject": "a. person"}))
    assert not consent_matches(record, CONSENTED.model_copy(update={"subject": "Someone Else"}))
    assert not consent_matches(record, CONSENTED.model_copy(update={"release_sha256": "cd" * 32}))


# ── the store ─────────────────────────────────────────────────────────────────


def test_a_release_has_one_record_and_a_revocation_stands(tmp_path) -> None:
    store = ConsentStore(tmp_path)
    assert store.get(RELEASE) is None
    write_consent(tmp_path)
    assert store.get(RELEASE) == consent_record()
    assert (tmp_path / ".consent" / f"{RELEASE}.json").stat().st_mode & 0o077 == 0  # it names a person
    with pytest.raises(ConsentError, match="already a record"):
        store.create(consent_record())
    first = Revocation(requested_on="2026-05-01", effective_on="2026-05-01", by="B")
    assert store.revoke(RELEASE, first).revocation == first
    again = store.revoke(RELEASE, Revocation(requested_on="2026-09-01", effective_on="2026-09-01", by="C"))
    assert again.revocation == first and store.get(RELEASE).revocation == first
    assert store.find(RELEASE[:8]).release_sha256 == RELEASE
    with pytest.raises(ConsentError, match="at least its first 8"):
        store.find("ab")


def test_concurrent_revocations_keep_the_first(tmp_path, monkeypatch) -> None:
    write_consent(tmp_path)
    store = ConsentStore(tmp_path)
    real_get = store.get
    both_read = threading.Barrier(2)

    def slow_get(release):
        record = real_get(release)
        with contextlib.suppress(threading.BrokenBarrierError):
            both_read.wait(timeout=0.5)  # each revoke reads before either writes, unless one waits on the other
        return record

    monkeypatch.setattr(store, "get", slow_get)
    results: dict[str, object] = {}

    def revoke(by: str) -> None:
        try:
            results[by] = store.revoke(RELEASE, Revocation(requested_on="2026-05-01", effective_on="2026-05-01", by=by))
        except Exception as exc:  # noqa: BLE001 - the test reports whatever escaped
            results[by] = exc

    threads = [threading.Thread(target=revoke, args=(by,)) for by in ("B", "C")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert all(isinstance(r, cortex_consent.ConsentRecord) for r in results.values()), results
    kept = real_get(RELEASE).revocation
    assert kept is not None and results["B"].revocation == results["C"].revocation == kept
    assert sorted(p.name for p in store.dir.iterdir() if p.suffix == ".part") == []


def test_a_create_that_fails_part_way_leaves_no_record_behind(tmp_path, monkeypatch) -> None:
    import argus_mask.consent as consent_module

    real_fdopen = consent_module.os.fdopen

    class Full:
        def __init__(self, fd, *args, **kwargs):
            self.out = real_fdopen(fd, *args, **kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.out.close()

        def write(self, text):
            self.out.write(text[:10])
            self.out.flush()
            raise OSError("no space left on device")

    store = ConsentStore(tmp_path)
    monkeypatch.setattr(consent_module.os, "fdopen", Full)
    with pytest.raises(OSError, match="no space"):
        store.create(consent_record())
    monkeypatch.undo()
    assert store.get(RELEASE) is None and list(store.dir.iterdir()) == []  # nothing half-written, nothing to block
    store.create(consent_record())
    assert store.get(RELEASE) == consent_record()


def test_a_record_filed_under_another_hash_or_broken_is_refused(tmp_path) -> None:
    store = ConsentStore(tmp_path)
    store.dir.mkdir()
    (store.dir / f"{'cd' * 32}.json").write_text(consent_record().model_dump_json())
    (store.dir / f"{'ef' * 32}.json").write_text("{")
    records, broken = store.all()
    assert records == [] and set(broken) == {f"{'cd' * 32}.json", f"{'ef' * 32}.json"}
    assert "another release" in broken[f"{'cd' * 32}.json"]


# ── faces ─────────────────────────────────────────────────────────────────────


def test_a_consented_face_is_served_only_while_its_record_covers_it(tmp_path) -> None:
    make_face(tmp_path, "agreed", provenance=CONSENTED)
    store = FaceStore(tmp_path, clock=lambda: AT)
    with pytest.raises(FaceError, match="no consent record"):
        store.load("agreed")
    write_consent(tmp_path, uses=["video"])
    with pytest.raises(FaceError, match="does not cover the use 'avatar'"):
        store.load("agreed")
    assert store.load("agreed", use="video")[0].provenance.disclosure == FACE_DISCLOSURE
    ConsentStore(tmp_path).revoke(RELEASE, Revocation(requested_on="2026-05-01", effective_on="2026-05-01", by="B"))
    with pytest.raises(FaceError, match="revoked"):
        store.load("agreed", use="video")
    accepted, refused = store.scan()
    assert accepted == [] and "revoked" in refused["agreed"] and ".consent" not in refused


def test_a_face_under_someone_elses_release_is_refused(tmp_path) -> None:
    make_face(tmp_path, "agreed", provenance=CONSENTED.model_copy(update={"subject": "Someone Else"}))
    write_consent(tmp_path)
    with pytest.raises(FaceError, match="not the person"):
        FaceStore(tmp_path, clock=lambda: AT).load("agreed")


def test_the_server_labels_a_consented_face_and_answers_for_video(tmp_path) -> None:
    make_face(tmp_path, "agreed", provenance=CONSENTED)
    make_face(tmp_path, "test-head")
    write_consent(tmp_path, uses=["avatar"])
    with TestClient(create_app(Settings(assets_dir=tmp_path))) as c:
        face = c.get("/face/agreed").json()
        assert face["provenance"]["disclosure"] == FACE_DISCLOSURE and face["provenance"]["cleared"] is True
        assert c.get("/face/test-head").json()["provenance"]["disclosure"] is None
        assert c.get("/face/test-head/consent", params={"use": "video"}).json() == {
            "ok": True,
            "reason": None,
            "detail": "",
        }
        video = c.get("/face/agreed/consent", params={"use": "video"}).json()
        assert video["ok"] is False and video["reason"] == "use-not-covered"
        assert c.get("/face/agreed/consent", params={"use": "avatar"}).json()["ok"] is True
        assert c.get("/face/agreed/consent", params={"use": "parody"}).status_code == 422
        assert c.get("/face/nobody/consent", params={"use": "video"}).status_code == 404


# ── provenance: generated faces, and the label ────────────────────────────────


def test_a_generated_face_says_how_and_only_a_generated_one_does() -> None:
    made = Provenance(
        kind="synthetic",
        source="argus-darkroom",
        license="CC0-1.0",
        generator=Generator(model="sdxl-base-1.0", model_sha256="cd" * 32, seed=7, prompt="a portrait"),
    )
    assert Provenance.model_validate_json(made.model_dump_json()) == made
    with pytest.raises(ValidationError, match="was not generated"):
        Provenance(kind="stock", source="a pack", license="CC0", generator=Generator(model="x"))
    # The label is derived like ``cleared``: a dumped one is recomputed, never believed.
    dumped = CONSENTED.model_dump() | {"disclosure": None}
    assert Provenance.model_validate(dumped).disclosure == FACE_DISCLOSURE


def test_a_header_without_a_label_writes_the_take_it_wrote_before() -> None:
    header = StreamHeader(
        face_id="f",
        session_id="s",
        fps=30,
        seed=0,
        blendshapes=[],
        audio={"sample_rate": 16000},
        driver={"name": "energy"},
    )
    assert "disclosure" not in json.loads(line(header))
    labelled = header.model_copy(update={"disclosure": VOICE_DISCLOSURE})
    assert json.loads(line(labelled))["disclosure"] == VOICE_DISCLOSURE


def test_a_consented_voice_on_the_source_socket_is_labelled_for_its_viewers(tmp_path) -> None:
    make_face(tmp_path, "test-head")
    hello = {"sample_rate": 24000, "channels": 1, "format": "f32le", "disclose": True}
    with (
        TestClient(create_app(Settings(assets_dir=tmp_path))) as c,
        c.websocket_connect("/session/test-head/view") as viewer,
        c.websocket_connect("/session/test-head/source") as source,
    ):
        source.send_text(json.dumps(hello))
        assert source.receive_json()["type"] == "ready"
        header = viewer.receive_json()
        source.send_text(json.dumps({"type": "end"}))
        source.receive_json()
    assert header["type"] == "header" and header["disclosure"] == VOICE_DISCLOSURE


# ── voices ────────────────────────────────────────────────────────────────────


def make_voice(voices, voice_id="a-person-warm", *, kind="consented", delivery="warm", tts="http://127.0.0.1:9"):
    folder = voices / voice_id
    folder.mkdir(parents=True)
    source = {"kind": kind, "speaker": "A. Person", "release_sha256": RELEASE, "confirmed": True}
    record = {"id": voice_id, "delivery": delivery, "tts": tts, "source": source}
    (folder / "voice.json").write_text(json.dumps(record))
    (folder / "clip-1.wav").write_bytes(b"RIFF")
    return folder


def test_a_consented_voice_is_spoken_only_while_its_record_covers_it(tmp_path) -> None:
    voices, consents = tmp_path / "voices", ConsentStore(tmp_path)
    make_voice(voices)
    make_voice(voices, "a-person-serious", delivery="serious")
    make_voice(voices, "made-up", kind="generated")
    assert "no consent record" in voice_refusal(voices, consents, "clone:a-person-warm", use="avatar", at=AT)
    write_consent(tmp_path)
    assert voice_refusal(voices, consents, "clone:a-person-warm", use="avatar", at=AT) is None
    assert "does not cover the use 'training'" in voice_refusal(
        voices, consents, "a-person-warm", use="training", at=AT
    )
    assert "delivery 'serious'" in voice_refusal(voices, consents, "a-person-serious", use="avatar", at=AT)
    # Not a consented voice made here: nothing to check.
    for other in ("made-up", "speaker:Rosemary", "0", "elsewhere", "../a-person-warm"):
        assert voice_refusal(voices, consents, other, use="training", at=AT) is None
    assert voice_disclosed(voices, "a-person-warm") and not voice_disclosed(voices, "made-up")
    assert voice_of({"voice_clone_id": "a-person-warm"}, "made-up") == "a-person-warm"
    assert voice_of({"text": "hi"}, "made-up") == "made-up"
    # Over HTTP a speaker is the voice (not the default clone); on Wyoming it is a speaker of the default voice.
    assert voice_of({"speaker": 3}, "a-person-warm") == "speaker:3"
    assert voice_of({"speaker": "3"}, "a-person-warm", wyoming=True) == "a-person-warm"


def test_a_revocation_names_its_recorder_briefly(tmp_path) -> None:
    write_consent(tmp_path)
    with pytest.raises(ConsentError, match="at most"):
        ConsentStore(tmp_path).revoke(RELEASE, Revocation(requested_on=AT.date(), effective_on=AT.date(), by="x" * 500))
    assert ConsentStore(tmp_path).get(RELEASE).revocation is None


def test_speak_refuses_a_revoked_voice_before_any_tts(tmp_path) -> None:
    make_face(tmp_path, "test-head")
    make_voice(tmp_path / "voices")
    write_consent(tmp_path)
    ConsentStore(tmp_path).revoke(RELEASE, Revocation(requested_on="2026-02-01", effective_on="2026-02-01", by="B"))
    settings = Settings(assets_dir=tmp_path, tts_url="http://127.0.0.1:9/synthesise", voices_dir=tmp_path / "voices")
    with TestClient(create_app(settings)) as c:
        reply = c.post("/speak", json={"face": "test-head", "text": "Hello.", "voice": "clone:a-person-warm"})
    assert reply.status_code == 403 and "revoked" in reply.json()["detail"]


def test_speak_refuses_a_voice_revoked_while_the_speech_was_made(tmp_path, monkeypatch) -> None:
    make_face(tmp_path, "test-head")
    make_voice(tmp_path / "voices")
    write_consent(tmp_path)
    settings = Settings(assets_dir=tmp_path, tts_url="http://127.0.0.1:9/synthesise", voices_dir=tmp_path / "voices")
    app = create_app(settings)

    async def synthesise(*args: object, **kwargs: object):
        gone = Revocation(requested_on="2026-02-01", effective_on="2026-02-01", by="B")
        ConsentStore(tmp_path).revoke(RELEASE, gone)
        return tone(0.2).astype("<f4").tobytes(), AudioFormat(sample_rate=24000, channels=1, format="f32le"), 0.0

    monkeypatch.setattr(client, "synthesise", synthesise)
    with TestClient(app) as c:
        reply = c.post("/speak", json={"face": "test-head", "text": "Hello.", "voice": "clone:a-person-warm"})
    assert reply.status_code == 403 and "revoked" in reply.json()["detail"]
    assert app.state.stages["test-head"].header is None  # nothing was announced to a screen


def test_say_refuses_a_voice_out_of_scope(tmp_path, monkeypatch) -> None:
    make_voice(tmp_path / "voices", delivery="serious")
    write_consent(tmp_path)
    monkeypatch.setenv("ARGUS_MASK_ASSETS_DIR", str(tmp_path))
    monkeypatch.setenv("ARGUS_MASK_VOICES_DIR", str(tmp_path / "voices"))
    result = CliRunner().invoke(
        cli, ["say", "Hello.", "--face", "f", "--tts-url", "http://127.0.0.1:9/synthesise", "--voice", "a-person-warm"]
    )
    assert result.exit_code == 1 and "delivery 'serious'" in result.output


# ── revocation ────────────────────────────────────────────────────────────────


def test_one_trash_failure_does_not_stop_the_rest_of_a_revocation(tmp_path, monkeypatch) -> None:
    """A folder that will not move is reported and left. Later voices are still deleted, and later faces still go."""
    import errno  # noqa: PLC0415

    from argus_mask import consent as consent_mod  # noqa: PLC0415

    voices = tmp_path / "voices"
    make_voice(voices, "a-person-neutral")
    make_voice(voices)
    make_face(tmp_path, "agreed", provenance=CONSENTED)
    make_face(tmp_path, "zulu", provenance=CONSENTED)
    write_consent(tmp_path)
    real = consent_mod._trash

    def stuck(folder, bin_, stamp):  # noqa: ANN001
        if folder.name in {"a-person-neutral", "agreed"}:
            raise OSError(errno.EPERM, f"{folder} could not be moved")
        return real(folder, bin_, stamp)

    monkeypatch.setattr(consent_mod, "_trash", stuck)
    done = withdraw(
        tmp_path,
        voices,
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda url, voice_id: None,
    )
    assert "could not be moved" in done.voices_failed["a-person-neutral"]
    assert (voices / "a-person-neutral").is_dir()
    assert done.voices_removed == ["a-person-warm"]
    # A face that would not move is a removal that failed, by its id: not a folder that could not be read.
    assert "could not be moved" in done.faces_failed["agreed"] and done.unreadable == {}
    assert (tmp_path / "agreed").is_dir()
    assert done.faces_trashed == ["zulu"]
    assert (tmp_path / ".trash" / "zulu-t" / "manifest.json").is_file()


def test_consent_revoke_names_a_face_that_would_not_move_as_a_removal_that_failed(tmp_path, monkeypatch) -> None:
    """Its manifest was read and it is known to be under the release: the CLI says the face is still there and what
    to remove, not that a folder could not be read."""
    import errno  # noqa: PLC0415

    from argus_mask import consent as consent_mod  # noqa: PLC0415

    make_face(tmp_path, "agreed", provenance=CONSENTED)
    write_consent(tmp_path)

    def stuck(folder, bin_, stamp):  # noqa: ANN001
        raise OSError(errno.EPERM, f"{folder} could not be moved")

    monkeypatch.setattr(consent_mod, "_trash", stuck)
    args = ["consent", "revoke", RELEASE[:10], "--by", "B", "--assets", str(tmp_path), "--voices", str(tmp_path / "v")]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1, result.output
    assert "face agreed: not moved to the trash" in result.output and f"remove {tmp_path / 'agreed'}" in result.output
    assert "still in the assets folder" in result.output
    assert "could not be read" not in result.output and "is unknown" not in result.output


def test_revoking_deletes_the_voices_and_trashes_the_faces(tmp_path) -> None:
    voices = tmp_path / "voices"
    make_voice(voices)
    make_voice(voices, "a-person-neutral", delivery="neutral", tts="")  # no service named: kept, to delete by hand
    make_voice(voices, "made-up", kind="generated").joinpath("voice.json").write_text(
        json.dumps({"source": {"kind": "generated", "generator": "x"}})
    )
    make_face(tmp_path, "agreed", provenance=CONSENTED)
    make_face(tmp_path, "test-head")
    write_consent(tmp_path)
    deleted = []
    done = withdraw(
        tmp_path,
        voices,
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda url, voice_id: deleted.append((url, voice_id)),
    )
    assert deleted == [("http://127.0.0.1:9/synthesise", "a-person-warm")]
    assert done.voices_removed == ["a-person-warm"] and list(done.voices_failed) == ["a-person-neutral"]
    assert "names no TTS service" in done.voices_failed["a-person-neutral"] and (voices / "a-person-neutral").is_dir()
    assert done.faces_trashed == ["agreed"] and not done.pending
    assert sorted(p.name for p in (voices / ".trash").iterdir()) == ["a-person-warm-t"]
    assert (tmp_path / ".trash" / "agreed-t" / "manifest.json").is_file()
    assert (voices / "made-up").is_dir() and (tmp_path / "test-head").is_dir()
    assert ConsentStore(tmp_path).get(RELEASE).revocation.by == "B"  # the record stays, revoked


def test_a_revocation_never_trashes_into_an_earlier_one(tmp_path) -> None:
    """Two revocations within one stamp (the CLI's is to the second) that trash folders of the same name: each gets
    its own place in the bin, never the inside of the other's."""
    make_face(tmp_path, "agreed", provenance=CONSENTED)
    write_consent(tmp_path)
    earlier = tmp_path / ".trash" / "agreed-t"
    earlier.mkdir(parents=True)
    (earlier / "manifest.json").write_text("{}")
    done = withdraw(
        tmp_path,
        tmp_path / "voices",
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda url, voice_id: None,
    )
    assert done.faces_trashed == ["agreed"]
    assert sorted(p.name for p in earlier.iterdir()) == ["manifest.json"]  # the earlier one, untouched
    assert (tmp_path / ".trash" / "agreed-t-2" / "manifest.json").is_file()


def test_a_bin_entry_made_between_the_check_and_the_move_is_never_moved_into(tmp_path, monkeypatch) -> None:
    """Another revocation takes the bin name just before this one moves there: the folder still gets a name of its
    own, never the inside of the other's entry, which is left as it was."""
    import os
    import shutil
    from pathlib import Path

    from argus_mask import consent

    make_face(tmp_path, "agreed", provenance=CONSENTED)
    write_consent(tmp_path)
    other = tmp_path / ".trash" / "agreed-t"

    def racing(move):  # noqa: ANN001, ANN202 - shutil.move / os.rename, with the other revocation landing first
        def raced(src, dst, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
            if Path(dst) == other and not (other / "manifest.json").exists():
                other.mkdir(parents=True, exist_ok=True)
                (other / "manifest.json").write_text("{}")
            return move(src, dst, *args, **kwargs)

        return raced

    monkeypatch.setattr(consent.shutil, "move", racing(shutil.move))
    monkeypatch.setattr(consent.os, "rename", racing(os.rename))
    done = withdraw(
        tmp_path,
        tmp_path / "voices",
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda url, voice_id: None,
    )
    assert done.faces_trashed == ["agreed"]
    assert sorted(p.name for p in other.iterdir()) == ["manifest.json"]  # the other's entry, untouched
    assert (tmp_path / ".trash" / "agreed-t-2" / "manifest.json").is_file()


def test_revoking_trashes_into_a_bin_on_another_filesystem(tmp_path, monkeypatch) -> None:
    """A bin on its own volume cannot be renamed into (EXDEV): the folder is copied there and removed instead."""
    import errno
    import os
    from pathlib import Path

    voices = tmp_path / "voices"
    make_voice(voices)
    make_face(tmp_path, "agreed", provenance=CONSENTED)
    write_consent(tmp_path)
    moved = {voices / "a-person-warm", tmp_path / "agreed"}

    def no_cross_device(rename):  # noqa: ANN001, ANN202 - os.rename / os.replace, refusing a move into a bin
        def guarded(src, dst, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
            if Path(src) in moved:
                raise OSError(errno.EXDEV, "Invalid cross-device link", str(src))
            return rename(src, dst, *args, **kwargs)

        return guarded

    monkeypatch.setattr(os, "rename", no_cross_device(os.rename))
    monkeypatch.setattr(os, "replace", no_cross_device(os.replace))
    done = withdraw(
        tmp_path,
        voices,
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda url, voice_id: None,
    )
    assert done.voices_removed == ["a-person-warm"] and done.faces_trashed == ["agreed"]
    assert not any(path.exists() for path in moved)
    assert (voices / ".trash" / "a-person-warm-t" / "voice.json").is_file()
    assert (tmp_path / ".trash" / "agreed-t" / "manifest.json").is_file()


def _cross_device(monkeypatch) -> None:  # noqa: ANN001
    """Every rename into a bin fails as a move to another filesystem would (EXDEV)."""
    import errno
    import os

    real = os.rename

    def guarded(src, dst, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if ".trash" in str(dst):
            raise OSError(errno.EXDEV, "Invalid cross-device link", str(src))
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", guarded)


def test_a_copy_to_another_filesystem_that_fails_leaves_nothing_in_the_bin(tmp_path, monkeypatch) -> None:
    """The copy breaks partway: the folder is untouched and no half copy is left under a name of its own."""
    import shutil

    from argus_mask.consent import _trash

    folder = tmp_path / "agreed"
    folder.mkdir()
    (folder / "manifest.json").write_text("{}")
    _cross_device(monkeypatch)

    def half_copy(src, dst, **kwargs):  # noqa: ANN001, ANN003, ANN202
        (dst / "manifest.json").write_text("{")
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copytree", half_copy)
    with pytest.raises(OSError, match="disk full"):
        _trash(folder, tmp_path / ".trash", "t")
    assert (folder / "manifest.json").read_text() == "{}"
    assert list((tmp_path / ".trash").iterdir()) == []


def test_a_folder_that_is_a_link_is_refused_before_anything_is_copied(tmp_path, monkeypatch) -> None:
    """A link to the folder, with the bin on another filesystem: refused up front, saying what it is and what to do,
    never 'copied but only partly removed' (nothing was removed) with a copy left in the bin."""
    from argus_mask.consent import _trash

    real = tmp_path / "elsewhere"
    real.mkdir()
    (real / "manifest.json").write_text("{}")
    folder = tmp_path / "agreed"
    folder.symlink_to(real)
    _cross_device(monkeypatch)
    with pytest.raises(OSError, match="is a link to") as refused:
        _trash(folder, tmp_path / ".trash", "t")
    assert "Replace the link with the folder" in str(refused.value)
    assert folder.is_symlink() and (real / "manifest.json").read_text() == "{}"
    assert not (tmp_path / ".trash").exists() or list((tmp_path / ".trash").iterdir()) == []


def test_a_rename_that_cannot_replace_the_reserved_folder_stops_with_what_to_do(tmp_path, monkeypatch) -> None:
    """Where a rename onto an empty folder fails EEXIST (not POSIX's replace), the reservation is not someone else's:
    no loop through endless empty names in the bin, but one error saying how to finish by hand."""
    import errno
    import os

    from argus_mask.consent import _trash

    folder = tmp_path / "agreed"
    folder.mkdir()
    (folder / "manifest.json").write_text("{}")
    tries = []

    def no_replace(src, dst, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        tries.append(dst)
        if len(tries) > 20:
            raise RuntimeError("looped through the bin")
        raise FileExistsError(errno.EEXIST, "File exists", str(dst))

    monkeypatch.setattr(os, "rename", no_replace)
    with pytest.raises(OSError, match="does not let a rename replace a folder"):
        _trash(folder, tmp_path / ".trash", "t")
    assert len(tries) == 1
    assert (folder / "manifest.json").read_text() == "{}"
    assert list((tmp_path / ".trash").iterdir()) == []


def test_a_delete_after_the_copy_that_fails_says_the_folder_is_only_partly_gone(tmp_path, monkeypatch) -> None:
    """The copy is whole but the delete breaks: the error names the folder, the copy and what to do, not a bare
    OSError that a caller could take for a revocation done."""
    import shutil

    from argus_mask.consent import _trash

    folder = tmp_path / "agreed"
    folder.mkdir()
    (folder / "manifest.json").write_text("{}")
    _cross_device(monkeypatch)
    monkeypatch.setattr(shutil, "rmtree", lambda path, **kwargs: (_ for _ in ()).throw(PermissionError(13, "denied")))
    with pytest.raises(OSError, match="only partly removed") as failed:
        _trash(folder, tmp_path / ".trash", "t")
    assert "agreed-t" in str(failed.value) and "run the revocation again" in str(failed.value)
    assert (tmp_path / ".trash" / "agreed-t" / "manifest.json").read_text() == "{}"


def test_a_folder_revoking_cannot_read_is_reported_not_passed_over(tmp_path) -> None:
    """A voice.json or manifest.json that will not parse may be one made under the release: it is named, and the
    CLI fails so the person fixes or removes it and runs revoke again."""
    from typer.testing import CliRunner

    from argus_mask.cli import app as cli

    voices = tmp_path / "voices"
    make_voice(voices)
    (voices / "garbled").mkdir()
    (voices / "garbled" / "voice.json").write_text("{not json")
    make_face(tmp_path, "agreed", provenance=CONSENTED)
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "manifest.json").write_text("")
    write_consent(tmp_path)
    done = withdraw(
        tmp_path,
        voices,
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda url, voice_id: None,
    )
    assert done.voices_removed == ["a-person-warm"] and done.faces_trashed == ["agreed"]
    assert sorted(f.rsplit("/", 1)[-1] for f in done.unreadable) == ["broken", "garbled"]
    assert "voice.json could not be read" in done.unreadable[str(voices / "garbled")]

    # The CLI on assets with nothing unreadable: the garbled voice alone must fail it, and be the one it names.
    assets = tmp_path / "assets2"
    assets.mkdir()
    write_consent(assets)
    (tmp_path / "voices2" / "garbled").mkdir(parents=True)
    (tmp_path / "voices2" / "garbled" / "voice.json").write_text("{")
    again = CliRunner().invoke(
        cli,
        [
            "consent",
            "revoke",
            RELEASE[:10],
            "--by",
            "B",
            "--assets",
            str(assets),
            "--voices",
            str(tmp_path / "voices2"),
        ],
    )
    assert again.exit_code == 1 and "could not be read" in again.output and "run this again" in again.output
    said = " ".join(again.output.split())  # however the console wrapped it
    assert "garbled" in said and "voice.json could not be read" in said and "broken" not in said, again.output


@pytest.mark.parametrize("held", ["null", "[]", '"a voice"', "3"])
def test_a_record_that_is_no_json_object_is_reported_by_a_revocation(held: str, tmp_path) -> None:
    """It parses, but says no more about its release than a file that does not: passed over, the revocation would
    read as complete."""
    voices = tmp_path / "voices"
    (voices / "odd").mkdir(parents=True)
    (voices / "odd" / "voice.json").write_text(held)
    (tmp_path / "blank").mkdir()
    (tmp_path / "blank" / "manifest.json").write_text(held)
    write_consent(tmp_path)
    done = withdraw(
        tmp_path,
        voices,
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda url, voice_id: None,
    )
    assert set(done.unreadable) == {str(voices / "odd"), str(tmp_path / "blank")}
    assert all("not an object" in why for why in done.unreadable.values())
    assert (voices / "odd" / "voice.json").is_file() and (tmp_path / "blank" / "manifest.json").is_file()


def test_a_voice_the_service_renamed_is_checked_and_revoked_by_the_service_s_id(tmp_path) -> None:
    """A service may give a voice its own id (echo's grok engine: xAI's) and list it by that. The record is found by
    it, so the consent check still applies, and revoking deletes that id: ours would be a 404, read as "gone", and
    the person's voice would stay on the service."""
    voices, consents = tmp_path / "voices", ConsentStore(tmp_path)
    folder = make_voice(voices)
    record = json.loads((folder / "voice.json").read_text())
    # Three different ids, so a check or delete by the wrong one cannot pass: ours (the folder), the service's
    # (companion_id), and voice_clone_id, which on Miso is a file path and never names the voice to the service.
    record["service"] = {"companion_id": "k3x9q2ab", "voice_clone_id": "/clones/k3x9q2ab.wav", "engine": "grok"}
    assert record["id"] not in ("k3x9q2ab", "/clones/k3x9q2ab.wav")
    (folder / "voice.json").write_text(json.dumps(record))
    assert "no consent record" in voice_refusal(voices, consents, "clone:k3x9q2ab", use="avatar", at=AT)
    assert voice_disclosed(voices, "clone:k3x9q2ab")
    assert not voice_disclosed(voices, "clone:/clones/k3x9q2ab.wav")
    write_consent(tmp_path)
    assert voice_refusal(voices, consents, "clone:k3x9q2ab", use="avatar", at=AT) is None
    deleted = []
    withdraw(
        tmp_path,
        voices,
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda url, voice_id: deleted.append(voice_id),
    )
    assert deleted == ["k3x9q2ab"]


def test_a_voice_whose_service_is_down_stays_refused_until_a_rerun(tmp_path) -> None:
    voices = tmp_path / "voices"
    make_voice(voices)
    write_consent(tmp_path)
    revocation = Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B")

    def down(url, voice_id):
        raise OSError("connection refused")

    done = withdraw(tmp_path, voices, RELEASE, revocation, today=date(2026, 6, 1), stamp="t", delete_clone=down)
    assert "connection refused" in done.voices_failed["a-person-warm"] and (voices / "a-person-warm").is_dir()
    assert "revoked" in voice_refusal(
        voices, ConsentStore(tmp_path), "a-person-warm", use="avatar", at=at("2026-06-01")
    )

    class Gone(Exception):
        status = 404

    def gone(url, voice_id):
        raise Gone

    (left,) = outstanding(tmp_path, voices, today=date(2026, 6, 1))
    assert (left.voice_id, left.tts, left.release_sha256) == ("a-person-warm", "http://127.0.0.1:9", RELEASE)
    again = withdraw(tmp_path, voices, RELEASE, revocation, today=date(2026, 6, 2), stamp="u", delete_clone=gone)
    assert again.voices_removed == ["a-person-warm"] and not (voices / "a-person-warm").exists()
    assert outstanding(tmp_path, voices, today=date(2026, 6, 2)) == []
    # A second run that had read the voice as outstanding before this one finished: done, not a failure.
    assert finish(voices, left, stamp="v", delete_clone=gone) is None


def test_only_a_revoked_voice_is_ever_outstanding_or_finished(tmp_path) -> None:
    """The same name taken by another voice since is not the one revoked; a voice in force is not outstanding."""
    voices = tmp_path / "voices"
    make_voice(voices)
    make_voice(voices, "made-up", kind="generated")
    write_consent(tmp_path)
    assert outstanding(tmp_path, voices, today=date(2026, 6, 1)) == []
    other = Outstanding("a-person-warm", "http://127.0.0.1:9", "cd" * 32, date(2026, 6, 1))
    assert finish(voices, other, stamp="t", delete_clone=lambda *_: pytest.fail("deleted another voice")) is None
    assert (voices / "a-person-warm" / "voice.json").is_file()


def test_consent_list_names_a_revoked_voice_still_on_its_service(tmp_path) -> None:
    make_voice(tmp_path / "voices")
    write_consent(tmp_path)
    ConsentStore(tmp_path).revoke(RELEASE, Revocation(requested_on="2026-01-11", effective_on="2026-01-11", by="B"))
    listed = CliRunner().invoke(
        cli, ["consent", "list", "--assets", str(tmp_path), "--voices", str(tmp_path / "voices")]
    )
    assert listed.exit_code == 0 and "voice a-person-warm: revoked from 2026-01-11" in listed.output
    assert "http://127.0.0.1:9" in listed.output and "consent revoke" in listed.output


def test_a_revocation_for_later_removes_nothing_yet(tmp_path) -> None:
    make_voice(tmp_path / "voices")
    write_consent(tmp_path)
    done = withdraw(
        tmp_path,
        tmp_path / "voices",
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-07-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda *_: pytest.fail("deleted before the revocation took effect"),
    )
    assert done.pending and (tmp_path / "voices" / "a-person-warm").is_dir()


# ── the CLI ───────────────────────────────────────────────────────────────────


def test_consent_new_list_and_revoke(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_MASK_ASSETS_DIR", str(tmp_path / "assets"))
    monkeypatch.setenv("ARGUS_MASK_VOICES_DIR", str(tmp_path / "voices"))
    release, image, clip = tmp_path / "release.pdf", tmp_path / "front.jpg", tmp_path / "read.wav"
    release.write_bytes(b"a signed release, as bytes")
    image.write_bytes(b"a frontal image")
    clip.write_bytes(b"a reference clip")
    runner = CliRunner()
    base = ["consent", "new", "--release", str(release), "--subject", "A. Person", "--collected-by", "B. Collector"]
    base += ["--signed-on", "2026-01-10", "--age-checked-by", "B. Collector", "--revocable", "--on-revoke", "delete"]
    missing = runner.invoke(cli, [*base, "--use", "avatar", "--voice"])
    assert missing.exit_code == 1 and "deliveries" in missing.output
    made = runner.invoke(
        cli,
        [*base, "--use", "avatar", "--use", "speech", "--face", "--voice", "--delivery", "warm"]
        + ["--reference-image", str(image), "--reference-recording", str(clip)],
    )
    assert made.exit_code == 0, made.output
    store = ConsentStore(tmp_path / "assets")
    (record,) = store.all()[0]
    assert record.subject == "A. Person" and uses_of(record) == ["avatar", "speech"] and record.age_check.checked_on
    written = (store.dir / f"{record.release_sha256}.json").read_text()
    assert "a signed release" not in written and "frontal" not in written  # hashes only
    assert runner.invoke(cli, [*base, "--use", "avatar", "--face", "--reference-image", str(image)]).exit_code == 1

    listed = runner.invoke(cli, ["consent", "list"])
    assert listed.exit_code == 0 and "A. Person" in listed.output and "holds" in listed.output

    revoked = runner.invoke(cli, ["consent", "revoke", record.release_sha256[:10], "--by", "B. Collector"])
    assert revoked.exit_code == 0, revoked.output
    assert "revoked from" in revoked.output and "recordings already made: delete" in revoked.output
    assert "revoked" in runner.invoke(cli, ["consent", "list"]).output


def test_mask_reads_today_as_cortex_does_in_utc() -> None:
    # 01:00 on 2 June in UTC+8 is still 1 June in UTC: a revocation dated "today" must not be a day ahead of
    # cortex's check, or the release would stay in force for the rest of the UTC day.
    east = datetime.fromisoformat("2026-06-02T01:00:00+08:00")
    assert utc_today(east) == date(2026, 6, 1)
    revoked = consent_record(revocation=Revocation(requested_on=utc_today(east), effective_on=utc_today(east), by="B"))
    assert consent_valid(revoked, use="avatar", likeness="face", at=east).reason == "revoked"


def test_speech_and_avatar_are_checked_apart(tmp_path) -> None:
    """A record covering only ``speech`` lets a voice be tried with no face, not spoken through one; a record covering
    only ``avatar`` is the other way about."""
    voices, consents = tmp_path / "voices", ConsentStore(tmp_path)
    make_voice(voices)
    write_consent(tmp_path, uses=["speech"])
    assert voice_refusal(voices, consents, "a-person-warm", use="speech", at=AT) is None
    assert "does not cover the use 'avatar'" in voice_refusal(voices, consents, "a-person-warm", use="avatar", at=AT)
    other = tmp_path / "other"
    other.mkdir()
    make_voice(voices, "a-person-neutral", delivery="neutral")
    consents = ConsentStore(other)
    write_consent(other, uses=["avatar"])
    assert voice_refusal(voices, consents, "a-person-neutral", use="avatar", at=AT) is None
    assert "does not cover the use 'speech'" in voice_refusal(voices, consents, "a-person-neutral", use="speech", at=AT)


def test_the_consent_doc_names_the_use_each_voice_path_checks() -> None:
    """docs/consent.md's enforcement table and the code agree: a face on a screen is ``avatar``, the voice alone
    (the Voices page's Try) is ``speech``."""
    rows = {
        line.split("|")[1].strip(): line.split("|")[2].strip()
        for line in (Path(__file__).parents[1] / "docs" / "consent.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| ") and line.count("|") == 4
    }
    say = next(use for where, use in rows.items() if "POST /speak" in where)
    assert say.startswith("`avatar`") and "Try" not in next(w for w in rows if "POST /speak" in w)
    assert next(use for where, use in rows.items() if "Try" in where) == "`speech`"


def test_revoking_refuses_a_folder_containing_an_escaping_symlink(tmp_path: Path, monkeypatch) -> None:
    """A symlink inside a revoked folder pointing outside it must be refused before copying into the bin."""
    import errno

    from argus_mask.consent import _copy_then_delete

    secret = tmp_path / "outside-secret.txt"
    secret.write_text("still here")
    voices = tmp_path / "voices"
    voices.mkdir()
    face_dir = make_face(tmp_path, "agreed", provenance=CONSENTED)
    link = face_dir / "leak.txt"
    link.symlink_to(secret)
    write_consent(tmp_path)
    _cross_device(monkeypatch)

    done = withdraw(
        tmp_path,
        voices,
        RELEASE,
        Revocation(requested_on="2026-06-01", effective_on="2026-06-01", by="B"),
        today=date(2026, 6, 1),
        stamp="t",
        delete_clone=lambda url, voice_id: None,
    )
    assert done.faces_trashed == []
    assert "agreed" in done.faces_failed and done.unreadable == {}
    assert secret.read_text() == "still here"
    assert link.is_symlink()
    assert not (tmp_path / ".trash").exists() or list((tmp_path / ".trash").iterdir()) == []

    # Direct _copy_then_delete caller is protected too and cleans up the reserved target directory.
    to = tmp_path / "reserved"
    to.mkdir()
    with pytest.raises(OSError) as exc_info:
        _copy_then_delete(face_dir, to)
    assert exc_info.value.errno == errno.ELOOP
    assert not to.exists()
