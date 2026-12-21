"""The editor's Voices page: check clips, generate a candidate, make a voice with its provenance, try it, delete it."""

from __future__ import annotations

import io
import json
import socket
import threading
import time
import urllib.error
import wave
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest
from fastapi.testclient import TestClient

from argus_mask import client
from argus_mask.config import EditorSettings, Settings
from argus_mask.editor.app import create_editor_app
from argus_mask.editor.voices import VoiceStore
from tests.helpers import fake_tts, write_consent
from tests.test_voice import TEXT, speechlike

RELEASE = "ab" * 32


def wav(samples: np.ndarray, rate: int = 48000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return buffer.getvalue()


@pytest.fixture
def voices_page(tmp_path):
    @contextmanager
    def run(tts_url: str = ""):
        ed = EditorSettings(voices_dir=tmp_path / "voices", recordings_dir=tmp_path / "rec")
        with TestClient(create_editor_app(Settings(assets_dir=tmp_path / "assets", tts_url=tts_url), ed)) as c:
            yield c

    return run


def check(c, samples, transcript=TEXT, name="me.wav") -> dict:
    reply = c.post("/voice/check", params={"name": name, "transcript": transcript}, content=wav(samples))
    assert reply.status_code == 200, reply.text
    return reply.json()


def make_body(sha: str, **over) -> dict:
    return {
        "id": "ginger-warm",
        "name": "Ginger",
        "delivery": "warm",
        "clips": [{"sha": sha, "name": "me.wav", "transcript": TEXT}],
        "source": {"kind": "own", "confirmed": True},
    } | over


def test_a_clip_is_checked_and_kept_by_its_hash(voices_page, tmp_path) -> None:
    with voices_page() as c:
        good = check(c, speechlike())
        assert good["report"]["verdict"] == "good" and len(good["sha"]) == 64
        assert (tmp_path / "voices" / ".staged" / f"{good['sha']}.wav").is_file()
        served = c.get(f"/voice/clip/{good['sha']}")
        assert served.status_code == 200 and served.headers["content-type"] == "audio/wav"
        # an encoded slash is decoded before routing, so it never matches the clip route
        assert c.get("/voice/clip/..%2F..%2Fetc%2Fpasswd").status_code == 404
        # each of these reaches the clip route (no dot segment or slash for the client or router to take away) and is
        # refused there, by the handler
        for bad in [
            "....",
            "..%5C..%5Cetc%5Cpasswd",
            "g" * 64,
            good["sha"].upper(),
            good["sha"] + "%00",
            f"..{good['sha']}",
        ]:
            refused = c.get(f"/voice/clip/{bad}")
            assert refused.status_code == 404 and refused.json()["detail"] == "not a clip", bad
        assert c.get(f"/voice/clip/{'0' * 64}").status_code == 404
        noisy = check(c, speechlike(noise_db=-38.0), transcript="")
        assert noisy["report"]["verdict"] == "not suitable"
        both = c.post("/voice/assess", json=[good["report"], noisy["report"]]).json()
        assert both["metrics"]["usable"] == 1
        assert c.post("/voice/check", content=b"not a wav").status_code == 422
        assert c.post("/voice/assess", json=[{"nope": 1}]).status_code == 422
    assert "Voices" in c.get("/voices.html").text


def test_making_a_voice_needs_its_provenance(voices_page) -> None:
    with (
        fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": {"clones": []}}) as (tts, seen),
        voices_page(tts) as c,
    ):
        sha = check(c, speechlike())["sha"]
        for source, why in [
            ({"kind": "own"}, "confirm"),
            ({"kind": "film", "confirmed": True}, "one of"),
            ({"kind": "generated", "confirmed": True}, "names what made it"),
            ({"kind": "consented", "confirmed": True, "speaker": "A. Person"}, "sha256"),
            ({"kind": "consented", "confirmed": True, "release_sha256": RELEASE}, "name the consenting speaker"),
            ({"kind": "personal"}, "where the clips come from"),
        ]:
            refused = c.post("/voice/create", json=make_body(sha, source=source))
            assert refused.status_code == 422 and why in refused.json()["detail"], (source, refused.text)
        assert seen == []  # nothing reached the TTS service


def test_a_hosted_engine_is_never_sent_the_clips_and_says_where_to_make_the_voice(voices_page, tmp_path) -> None:
    """argus-echo's grok engine relays to xAI: the clips (a consenting person's voice) would leave the network under
    rules this page does not check. Refused before anything is sent, naming the local engine to use instead."""
    write_consent(tmp_path / "assets")
    hosted = {"clones": {"clones": []}, "health": {"engine": "grok", "device": "remote", "hosted": True}}
    with fake_tts(speechlike(1.0, 24000), 24000, voices=hosted) as (tts, seen), voices_page(tts) as c:
        sha = check(c, speechlike())["sha"]
        source = {"kind": "consented", "confirmed": True, "speaker": "A. Person", "release_sha256": RELEASE}
        refused = c.post("/voice/create", json=make_body(sha, source=source))
        assert refused.status_code == 422 and "grok" in refused.json()["detail"]
        assert "XTTS" in refused.json()["detail"] and "ARGUS_XTTS_URL" in refused.json()["detail"]
        assert seen == []  # nothing reached the service
        assert not list((tmp_path / "voices").glob("*/voice.json"))  # and no record of a voice that was not made


@pytest.mark.parametrize("voices", [None, {"clones": {"clones": []}, "health": None}], ids=["404", "not an object"])
def test_a_service_whose_health_does_not_answer_is_never_sent_the_clips(voices_page, tmp_path, voices) -> None:
    """Not knowing whether an engine is hosted is not knowing it is local: refused before anything is sent."""
    with fake_tts(speechlike(1.0, 24000), 24000, voices=voices) as (tts, seen), voices_page(tts) as c:
        sha = check(c, speechlike())["sha"]
        refused = c.post("/voice/create", json=make_body(sha))
        assert refused.status_code == 502, refused.text
        assert "/health" in refused.json()["detail"] and "no recording was sent" in refused.json()["detail"]
        assert seen == []  # nothing reached the service
        assert not list((tmp_path / "voices").glob("*/voice.json"))


def test_a_clone_whose_record_cannot_be_saved_is_deleted_from_the_service(voices_page, tmp_path, monkeypatch) -> None:
    """Revocation finds a voice by its voice.json alone: a clone left without one could never be deleted."""

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(VoiceStore, "write", full)
    with (
        fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": {"clones": []}}) as (tts, seen),
        voices_page(tts) as c,
    ):
        sha = check(c, speechlike())["sha"]
        failed = c.post("/voice/create", json=make_body(sha))
        assert failed.status_code == 500, failed.text
        assert "No space left" in failed.json()["detail"] and "was deleted from" in failed.json()["detail"]
        assert [next(iter(s)) for s in seen] == ["clone", "delete"] and seen[-1] == {"delete": "ginger-warm"}

        # The service will not delete it either: the answer names the clone and where it is, to delete by hand. A 404
        # is no proof it is gone: the service may have no delete route, or not know the clone by that id.
        for why in (client.ClientError("does not answer"), client.ServiceRefused("answered 404", 404)):

            def down(*_: object, why: Exception = why) -> None:
                raise why

            monkeypatch.setattr(client, "delete_voice", down)
            left = c.post("/voice/create", json=make_body(sha))
            assert left.status_code == 500, left.text
            assert "'ginger-warm'" in left.json()["detail"] and "by hand" in left.json()["detail"]
            assert tts.split("/synthesise")[0] in left.json()["detail"]


def test_a_clone_call_whose_answer_is_lost_says_the_clone_may_be_there(voices_page, monkeypatch) -> None:
    """The service may finish a clone after mask stops waiting for it: the person hears of it, and where it is."""

    def lost(*_: object) -> None:
        raise client.ReplyLost("timed out")

    monkeypatch.setattr(client, "clone_voice", lost)
    with fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": {"clones": []}}) as (tts, _), voices_page(tts) as c:
        reply = c.post("/voice/create", json=make_body(check(c, speechlike())["sha"]))
    assert reply.status_code == 502, reply.text
    assert "'ginger-warm'" in reply.json()["detail"] and "by hand" in reply.json()["detail"]
    assert tts.split("/synthesise")[0] in reply.json()["detail"]


def test_a_service_still_loading_its_model_is_waited_for_not_called_down(voices_page, monkeypatch) -> None:
    """argus-echo's engines answer /health with a 503 while they load: up, so not "check that the service is up"."""
    monkeypatch.setattr(client, "VOICES_LOADING_POLL_S", 0.01)
    open_http, busy = client.open_http, [503, 503]

    def loading(url, **kw):  # noqa: ANN001, ANN003, ANN202
        if url.endswith("/health") and busy:
            raise urllib.error.HTTPError(url, busy.pop(), "loading", None, None)
        return open_http(url, **kw)

    monkeypatch.setattr(client, "open_http", loading)
    with (
        fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": {"clones": []}}) as (tts, seen),
        voices_page(tts) as c,
    ):
        sha = check(c, speechlike())["sha"]
        made = c.post("/voice/create", json=make_body(sha))
        assert made.status_code == 200, made.text
        assert not busy

        monkeypatch.setattr(client, "VOICES_LOADING_WAIT_S", 0.0)
        busy.append(503)
        sent = len(seen)
        still = c.post("/voice/create", json=make_body(sha, id="ginger-cool"))
        assert still.status_code == 502 and "still loading" in still.json()["detail"], still.text
        assert len(seen) == sent  # nothing was sent


def test_a_clip_evicted_while_the_service_clones_is_still_kept_with_the_voice(
    voices_page, tmp_path, monkeypatch
) -> None:
    """The staged clips are a cache other uploads push files out of, and a clone takes minutes."""
    clone_voice = client.clone_voice

    def evicting(*args):  # noqa: ANN002, ANN202
        for staged in (tmp_path / "voices" / ".staged").glob("*.wav"):
            staged.unlink()
        return clone_voice(*args)

    monkeypatch.setattr(client, "clone_voice", evicting)
    with (
        fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": {"clones": []}}) as (tts, seen),
        voices_page(tts) as c,
    ):
        sha = check(c, speechlike())["sha"]
        made = c.post("/voice/create", json=make_body(sha))
    assert made.status_code == 200, made.text
    assert (tmp_path / "voices" / "ginger-warm" / "clip-1.wav").read_bytes() == wav(speechlike())
    assert not [s for s in seen if "delete" in s]


def test_a_personal_voice_records_where_it_came_from_and_is_not_cleared(voices_page) -> None:
    clones = {"clones": []}
    with fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": clones}) as (tts, _), voices_page(tts) as c:
        sha = check(c, speechlike())["sha"]
        made = c.post("/voice/create", json=make_body(sha, source={"kind": "personal", "origin": "a game character"}))
        assert made.status_code == 200, made.text
        assert made.json()["source"] == {"kind": "personal", "origin": "a game character", "cleared": False}


def test_each_generated_clip_keeps_what_made_it(voices_page) -> None:
    """Candidates from different speakers or descriptions: the record keeps each clip's own generator, beside the
    voice's one-line generator, so the provenance matches what produced each clip's audio."""
    with fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": {"clones": []}}) as (tts, _), voices_page(tts) as c:
        a, b = check(c, speechlike())["sha"], check(c, speechlike(f0=180.0))["sha"]
        clips = [
            {"sha": a, "name": "candidate-1.wav", "transcript": TEXT, "generated": True, "generator": "tts speaker 3"},
            {"sha": b, "name": "candidate-2.wav", "transcript": TEXT, "generated": True, "generator": "tts speaker 9"},
        ]
        source = {"kind": "generated", "confirmed": True, "generator": "tts speaker 3"}
        made = c.post("/voice/create", json=make_body(a, clips=clips, source=source))
        assert made.status_code == 200, made.text
        assert [clip.get("generator") for clip in made.json()["clips"]] == ["tts speaker 3", "tts speaker 9"]
        own = c.post("/voice/create", json=make_body(a, id="mine", clips=[{"sha": a, "transcript": TEXT}]))
        assert own.status_code == 200, own.text
        assert "generator" not in own.json()["clips"][0]


def test_a_voice_is_made_recorded_tried_and_deleted(voices_page, tmp_path) -> None:
    clones = {"clones": [{"companion_id": "inara-nobility", "name": "Inara"}]}
    write_consent(tmp_path / "assets", uses=["avatar", "video", "speech"])
    with fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": clones}) as (tts, seen), voices_page(tts) as c:
        sha = check(c, speechlike())["sha"]
        source = {"kind": "consented", "confirmed": True, "speaker": "A. Person", "release_sha256": RELEASE}
        made = c.post("/voice/create", json=make_body(sha, source=source))
        assert made.status_code == 200, made.text
        record = made.json()
        assert record["source"] == {
            "kind": "consented",
            "release_sha256": RELEASE,
            "speaker": "A. Person",
            "confirmed": True,
            "cleared": True,
        }
        assert (
            record["clips"][0]["sha256"] == sha
            and record["delivery"] == "warm"
            and record["check"]["verdict"] == "good"
        )
        sent = next(s for s in seen if "clone" in s)
        assert sent["clone"] == {"reference_text": TEXT, "companion_id": "ginger-warm", "voice_name": "Ginger"}
        assert sent["files"] == [("me.wav", len(wav(speechlike())))]
        folder = tmp_path / "voices" / "ginger-warm"
        assert (
            json.loads((folder / "voice.json").read_text())["id"] == "ginger-warm" and (folder / "clip-1.wav").is_file()
        )
        assert [v["id"] for v in c.get("/voice/state").json()["voices"]] == ["ginger-warm"]
        # the same id again, or one the TTS service already has, is refused
        assert c.post("/voice/create", json=make_body(sha, source=source)).status_code == 409
        taken = c.post("/voice/create", json=make_body(sha, id="inara-nobility", source=source))
        assert taken.status_code == 409 and "already has" in taken.json()["detail"]

        tried = c.post(
            "/voice/try", json={"voice": "ginger-warm", "text": "It is 9:30. Shall we start?", "temperature": 0.7}
        )
        assert tried.status_code == 200 and tried.content[:4] == b"RIFF"
        asked = [s for s in seen if "text" in s]
        assert asked[-1] == {
            "text": "It is nine thirty. Shall we start?",
            "voice_clone_id": "ginger-warm",
            "temperature": 0.7,
        }

        gone = c.delete("/voice/ginger-warm")
        assert gone.status_code == 200 and gone.json()["removed_from_tts"] and {"delete": "ginger-warm"} in seen
        assert not folder.exists() and any((tmp_path / "voices" / ".trash").iterdir())
        assert c.delete("/voice/inara-nobility").status_code == 404  # not made here: not deleted here


def test_a_voice_is_deleted_from_the_service_it_was_made_on_not_one_the_caller_names(voices_page, tmp_path) -> None:
    clones = {"clones": [{"companion_id": "inara-nobility", "name": "Inara"}]}
    write_consent(tmp_path / "assets", uses=["avatar", "video", "speech"])
    with fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": clones}) as (tts, seen), voices_page(tts) as c:
        sha = check(c, speechlike())["sha"]
        source = {"kind": "consented", "confirmed": True, "speaker": "A. Person", "release_sha256": RELEASE}
        assert c.post("/voice/create", json=make_body(sha, source=source)).status_code == 200
        folder = tmp_path / "voices" / "ginger-warm"
        # Another address (nothing listens there) does not stand in for the service that holds the clone.
        gone = c.delete("/voice/ginger-warm", params={"tts_url": "http://127.0.0.1:9"})
        assert gone.status_code == 200 and gone.json()["removed_from_tts"] and {"delete": "ginger-warm"} in seen
        assert not folder.exists()


def test_a_voice_whose_service_cannot_be_asked_to_delete_is_not_trashed(voices_page, tmp_path) -> None:
    with (
        fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": {"clones": []}}) as (tts, _seen),
        voices_page(tts) as c,
    ):
        folder = tmp_path / "voices" / "ginger-warm"
        folder.mkdir(parents=True)
        (folder / "voice.json").write_text(json.dumps({"id": "ginger-warm", "tts": "wyoming://host:10200"}))
        refused = c.delete("/voice/ginger-warm", params={"tts_url": tts})
        assert refused.status_code == 409 and "wyoming://host:10200" in refused.json()["detail"]
        assert folder.is_dir()


LISTED = {"clones": {"clones": [{"companion_id": "ginger-warm", "name": "Ginger"}]}}


@pytest.mark.parametrize(
    ("voices", "says"),
    [
        (LISTED, "still lists 'ginger-warm'"),
        ({"speakers": {"speakers": []}}, "gives no list of its clones"),
        ({"clones": {"clones": "soon"}}, "gives no list of its clones"),
        ({"clones": {"clones": []}}, None),
    ],
    ids=["still listed", "no list", "not a list", "not listed"],
)
def test_a_404_to_the_delete_trashes_a_voice_only_once_the_services_list_shows_the_clone_gone(
    voices_page, tmp_path, voices, says
) -> None:
    """A 404 is also what a service answers for an id it could not match: the record is the only way from here to the
    clone (a consent revocation finds it by the record), so it stays unless the service's own list has no such clone."""
    with fake_tts(speechlike(1.0, 24000), 24000, status=404, voices=voices) as (tts, seen), voices_page(tts) as c:
        folder = tmp_path / "voices" / "ginger-warm"
        folder.mkdir(parents=True)
        (folder / "voice.json").write_text(json.dumps({"id": "ginger-warm", "tts": tts.split("/synthesise")[0]}))
        answer = c.delete("/voice/ginger-warm")
        assert {"delete": "ginger-warm"} in seen
        if says is None:
            assert answer.status_code == 200 and answer.json() == {"id": "ginger-warm", "removed_from_tts": False}
            assert not folder.exists() and any((tmp_path / "voices" / ".trash").iterdir())
        else:
            detail = answer.json()["detail"]
            assert answer.status_code == 502 and says in detail and "the voice is kept" in detail, answer.text
            assert str(folder) in detail  # what to remove by hand, once the clone is known to be gone
            assert (folder / "voice.json").is_file() and not (tmp_path / "voices" / ".trash").exists()


def test_an_unsuitable_clip_is_not_made_into_a_voice(voices_page) -> None:
    with (
        fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": {"clones": []}}) as (tts, seen),
        voices_page(tts) as c,
    ):
        sha = check(c, speechlike(noise_db=-38.0))["sha"]
        refused = c.post("/voice/create", json=make_body(sha))
        assert refused.status_code == 422 and "Background noise" in refused.json()["detail"]
        assert seen == []


def test_generating_a_consented_voice_asks_the_same_consent_check_as_trying_it(voices_page, tmp_path) -> None:
    """A non-numeric speaker is a stored clone, with or without the ``clone:`` prefix. Without a covering record
    either form is refused before the TTS service is asked; with one, that same speaker is sent as the clone."""
    import time  # noqa: PLC0415

    script = "Good morning. I keep an eye on the systems, and I read out what matters."
    folder = tmp_path / "voices" / "a-person-warm"
    folder.mkdir(parents=True)
    (folder / "voice.json").write_text(
        json.dumps(
            {
                "id": "a-person-warm",
                "delivery": "warm",
                "source": {
                    "kind": "consented",
                    "speaker": "A. Person",
                    "release_sha256": RELEASE,
                    "confirmed": True,
                },
                "service": {},
            }
        )
    )
    with fake_tts(speechlike(1.0, 24000), 24000) as (tts, seen), voices_page(tts) as c:
        refused = c.post("/voice/generate", json={"script": script, "speaker": "a-person-warm"})
        assert refused.status_code == 403 and "may not be used" in refused.json()["detail"]
        refused_clone = c.post("/voice/generate", json={"script": script, "speaker": "clone:a-person-warm"})
        assert refused_clone.status_code == 403 and "may not be used" in refused_clone.json()["detail"]
        assert seen == []
        write_consent(tmp_path / "assets", uses=["avatar", "video", "speech"])
        allowed = c.post("/voice/generate", json={"script": script, "speaker": "a-person-warm"})
        assert allowed.status_code == 200, allowed.text
        end = time.monotonic() + 10
        job = allowed.json()
        while job["state"] == "running" and time.monotonic() < end:
            time.sleep(0.05)
            job = c.get(f"/voice/generate/{job['id']}").json()
        assert job["state"] == "done", job
        assert seen == [{"text": script, "voice_clone_id": "a-person-warm"}]


def test_a_synthetic_candidate_is_generated_and_checked(voices_page) -> None:
    import time  # noqa: PLC0415

    script = "Good morning. I keep an eye on the systems, and I read out what matters. Shall we start?"
    # stalled before its audio, so the first job is surely still running when the second is asked for
    with fake_tts(speechlike(6.0, 24000, lead=0.0, tail=0.0), 24000, stall_s=1.0) as (tts, seen), voices_page(tts) as c:
        job = c.post("/voice/generate", json={"script": script, "speaker": "1", "temperature": 0.8}).json()
        assert c.post("/voice/generate", json={"script": script}).status_code == 409  # one at a time
        end = time.monotonic() + 10
        while job["state"] == "running" and time.monotonic() < end:
            time.sleep(0.05)
            job = c.get(f"/voice/generate/{job['id']}").json()
        assert job["state"] == "done", job
        assert seen[0] == {"text": script, "speaker": "1", "temperature": 0.8}
        result = job["result"]
        assert result["transcript"] == script and len(result["sha"]) == 64
        # padded with quiet, so its edges pass
        assert next(ch for ch in result["report"]["checks"] if ch["id"] == "edges")["verdict"] == "good"
        assert c.get(f"/voice/clip/{result['sha']}").status_code == 200
        described = c.post("/voice/generate", json={"script": script, "description": "warm, calm, alto"}).json()
        end = time.monotonic() + 10
        while described["state"] == "running" and time.monotonic() < end:
            time.sleep(0.05)
            described = c.get(f"/voice/generate/{described['id']}").json()
        assert described["state"] == "done", described
        assert described["result"]["transcript"] == script and len(described["result"]["sha"]) == 64
        assert len(seen) == 2 and seen[-1] == {"text": script, "voice_description": "warm, calm, alto"}


def test_trying_or_generating_a_voice_needs_the_speech_use(voices_page, tmp_path) -> None:
    """A preview and a generated line are speech. A record that allows only avatar does not cover them."""
    script = "Good morning. I keep an eye on the systems, and I read out what matters."
    folder = tmp_path / "voices" / "a-person-warm"
    folder.mkdir(parents=True)
    (folder / "voice.json").write_text(
        json.dumps(
            {
                "id": "a-person-warm",
                "delivery": "warm",
                "source": {"kind": "consented", "speaker": "A. Person", "release_sha256": RELEASE, "confirmed": True},
                "service": {},
            }
        )
    )
    write_consent(tmp_path / "assets", uses=["avatar"])
    with fake_tts(speechlike(1.0, 24000), 24000) as (tts, seen), voices_page(tts) as c:
        tried = c.post("/voice/try", json={"voice": "a-person-warm", "text": "Hello there."})
        generated = c.post("/voice/generate", json={"script": script, "speaker": "a-person-warm"})
        assert tried.status_code == 403 and "may not be used" in tried.json()["detail"]
        assert generated.status_code == 403 and "may not be used" in generated.json()["detail"]
        assert seen == []


def test_a_voice_revoked_while_it_is_cloned_is_deleted_and_not_kept(voices_page, tmp_path, monkeypatch) -> None:
    """withdraw only sees a voice.json. One written after the clone would miss a revocation that landed during it."""
    from argus_mask.consent import ConsentStore, Revocation  # noqa: PLC0415
    from argus_mask.editor import app as editor_app  # noqa: PLC0415

    write_consent(tmp_path / "assets")
    real = editor_app.client.clone_voice

    def revoke_during(*args: object, **kwargs: object) -> dict:
        made = real(*args, **kwargs)
        ConsentStore(tmp_path / "assets").revoke(
            RELEASE, Revocation(requested_on="2026-01-10", effective_on="2026-01-10", by="B")
        )
        return made

    monkeypatch.setattr(editor_app.client, "clone_voice", revoke_during)
    with (
        fake_tts(speechlike(1.0, 24000), 24000, voices={"clones": {"clones": []}}) as (tts, seen),
        voices_page(tts) as c,
    ):
        sha = check(c, speechlike())["sha"]
        source = {"kind": "consented", "confirmed": True, "speaker": "A. Person", "release_sha256": RELEASE}
        refused = c.post("/voice/create", json=make_body(sha, source=source))
        assert refused.status_code == 403, refused.text
        assert "may not be made" in refused.json()["detail"]
        assert {"delete": "ginger-warm"} in seen
        assert not (tmp_path / "voices" / "ginger-warm" / "voice.json").exists()


@pytest.mark.parametrize("listed", [True, False], ids=["still listed", "not listed"])
def test_a_404_to_deleting_a_clone_just_made_is_not_taken_as_gone(voices_page, tmp_path, monkeypatch, listed) -> None:
    """The revocation landed while the clone was made, and the service answers 404 to its delete: the answer says the
    clone may still be there unless the service's list shows it is not."""
    from argus_mask.consent import ConsentStore, Revocation  # noqa: PLC0415
    from argus_mask.editor import app as editor_app  # noqa: PLC0415

    write_consent(tmp_path / "assets")
    real = editor_app.client.clone_voice

    clones: list[dict] = []  # what the service lists: the clone once made, if it lists it at all

    def revoke_during(*args: object, **kwargs: object) -> dict:
        made = real(*args, **kwargs)
        if listed:
            clones.append({"companion_id": "ginger-warm", "name": "Ginger"})
        ConsentStore(tmp_path / "assets").revoke(
            RELEASE, Revocation(requested_on="2026-01-10", effective_on="2026-01-10", by="B")
        )
        return made

    def not_found(*_: object) -> None:
        raise client.ServiceRefused("answered 404", 404)

    monkeypatch.setattr(editor_app.client, "clone_voice", revoke_during)
    monkeypatch.setattr(editor_app.client, "delete_voice", not_found)
    voices = {"clones": {"clones": clones}}
    with fake_tts(speechlike(1.0, 24000), 24000, voices=voices) as (tts, _seen), voices_page(tts) as c:
        sha = check(c, speechlike())["sha"]
        source = {"kind": "consented", "confirmed": True, "speaker": "A. Person", "release_sha256": RELEASE}
        refused = c.post("/voice/create", json=make_body(sha, source=source))
        assert refused.status_code == 403 and "may not be made" in refused.json()["detail"], refused.text
        assert ("still lists 'ginger-warm'" in refused.json()["detail"]) is listed
        assert ("delete it there" in refused.json()["detail"]) is listed
        assert not (tmp_path / "voices" / "ginger-warm" / "voice.json").exists()


def revoked_voice(tmp_path, tts: str, *, effective_on: str = "2026-01-11") -> None:
    """A consented voice made on *tts*, whose release is revoked, still in the voices folder."""
    from argus_mask.consent import ConsentStore, Revocation  # noqa: PLC0415

    write_consent(tmp_path / "assets")
    ConsentStore(tmp_path / "assets").revoke(
        RELEASE, Revocation(requested_on="2026-01-11", effective_on=effective_on, by="B")
    )
    folder = tmp_path / "voices" / "a-person-warm"
    folder.mkdir(parents=True)
    source = {"kind": "consented", "speaker": "A. Person", "release_sha256": RELEASE}
    record = {"id": "a-person-warm", "name": "A", "delivery": "warm", "tts": tts, "created": 0, "source": source}
    (folder / "voice.json").write_text(json.dumps(record | {"service": {"companion_id": "svc-7"}}))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def until(what, timeout_s: float = 10.0):
    """*what*()'s first true answer, or its last one."""
    deadline = time.monotonic() + timeout_s
    while not (found := what()) and time.monotonic() < deadline:
        time.sleep(0.02)
    return found


def test_a_failed_revocation_delete_is_shown_and_clears_once_the_service_confirms(
    voices_page, tmp_path, monkeypatch
) -> None:
    """#243: the service is down when the release is revoked, then comes back. Nobody runs the command again."""
    monkeypatch.setattr("argus_mask.editor.voices.RETRACT_EVERY_S", 0.05)
    port = free_port()
    tts = f"http://127.0.0.1:{port}"
    revoked_voice(tmp_path, tts)
    deleted = []

    class Service(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_DELETE(self) -> None:  # noqa: N802
            deleted.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status": "deleted"}')

    with voices_page() as c:
        assert until(lambda: [v for v in c.get("/voice/state").json()["outstanding"] if v["reason"]])
        (left,) = c.get("/voice/state").json()["outstanding"]
        assert left["id"] == "a-person-warm" and left["tts"] == tts and "not deleted from" in left["reason"]
        assert (tmp_path / "voices" / "a-person-warm" / "voice.json").is_file()

        server = HTTPServer(("127.0.0.1", port), Service)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            assert until(lambda: c.get("/voice/state").json()["outstanding"] == [])
        finally:
            server.shutdown()
            server.server_close()
        assert deleted == ["/clones/svc-7"]  # by the service's own id, once
        assert not (tmp_path / "voices" / "a-person-warm").exists()
        assert len(list((tmp_path / "voices" / ".trash").glob("a-person-warm-*"))) == 1


def test_health_is_degraded_while_a_revoked_voice_is_outstanding_and_names_nobody(voices_page, tmp_path) -> None:
    with voices_page() as c:
        assert c.get("/health").json()["checks"]["revoked_voices"]["ok"] is True
    revoked_voice(tmp_path, f"http://127.0.0.1:{free_port()}")
    with voices_page() as c:
        body = c.get("/health").json()
    assert body["status"] == "degraded" and body["checks"]["revoked_voices"]["ok"] is False
    assert "1 revoked voice" in body["checks"]["revoked_voices"]["detail"] and "a-person" not in json.dumps(body)


@pytest.mark.parametrize("why", ["read-only", "not yet in effect"])
def test_the_retry_deletes_nothing_it_may_not(tmp_path, monkeypatch, why) -> None:
    """A read-only editor deletes nothing but still says what is left; a revocation for later leaves nothing to do."""
    import asyncio  # noqa: PLC0415
    from datetime import UTC, datetime  # noqa: PLC0415

    from argus_mask.editor.voices import Retractions  # noqa: PLC0415

    revoked_voice(tmp_path, "http://127.0.0.1:9", effective_on="2026-01-11" if why == "read-only" else "2026-02-01")
    monkeypatch.setattr(client, "delete_voice", lambda *_: pytest.fail("deleted"))
    retractions = Retractions(
        tmp_path / "assets",
        tmp_path / "voices",
        lambda: datetime(2026, 1, 31, 23, tzinfo=UTC),
        read_only=why == "read-only",
    )
    asyncio.run(retractions.retry())
    assert [v["id"] for v in retractions.listing()] == (["a-person-warm"] if why == "read-only" else [])
    assert (tmp_path / "voices" / "a-person-warm").is_dir()


def test_a_wyoming_service_cannot_make_voices(voices_page) -> None:
    with voices_page("wyoming://127.0.0.1:1") as c:
        state = c.get("/voice/state").json()
        assert not state["can_make"] and "HTTP TTS" in state["reason"]
        sha = check(c, speechlike())["sha"]
        assert c.post("/voice/create", json=make_body(sha)).status_code == 422


def test_another_site_may_not_point_the_voices_page_at_a_host(voices_page) -> None:
    with voices_page("http://127.0.0.1:9/synthesise") as c:
        evil = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
        assert (
            c.post(
                "/voice/try", json={"voice": "x", "text": "hi", "tts_url": "http://10.0.0.1/synthesise"}, headers=evil
            ).status_code
            == 403
        )  # noqa: E501
        assert c.post("/voice/check", content=wav(speechlike(2.0)), headers=evil).status_code == 403
