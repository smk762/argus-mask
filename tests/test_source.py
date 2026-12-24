"""Guided source step (#167): generate, pick, upload, restyle — each way in and each refusal."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.testclient import TestClient

from argus_mask.backgrounds import Darkroom
from argus_mask.config import EditorSettings, Settings, SourceSettings
from argus_mask.consent import ConsentStore, Revocation
from argus_mask.editor.app import create_editor_app
from argus_mask.editor.guided import GuidedError, GuidedStore
from argus_mask.editor.source import SourceError, SourceJobs
from argus_mask.portraits import CHECKPOINT, prompt_for, subject_line
from tests.helpers import live_server, settle, write_consent
from tests.test_backgrounds import png

TODAY = datetime.now(UTC).date()


@contextmanager
def fake_portrait_darkroom(
    *,
    outcome: str = "passed",
    loras: list | None = None,
    image: bytes | None = None,
    records: list[dict] | None = None,
    policy: str = "default",
) -> Iterator[tuple[str, list[str], dict]]:
    """Darkroom routes the source step uses: generate, image, record, records. Yields (url, calls, state)."""
    picture = image if image is not None else png(64, 80)
    sha = hashlib.sha256(picture).hexdigest()
    calls: list[str] = []
    state: dict = {"n": 0, "by_id": {}}

    def make_record(body: dict, rid: str) -> dict:
        return {
            "id": rid,
            "darkroom_version": "0.4.0",
            "outcome": outcome,
            "outcome_reason": None if outcome == "passed" else "blocked",
            "request": {
                "final_prompt": body["user_prompt"],
                "expanded_prompt": None,
                "negative_prompt": body.get("negative_prompt", ""),
                "seed": body["seed"],
                "checkpoint": {"name": body.get("checkpoint") or CHECKPOINT},
                "sampling": body.get("sampling") or {},
                "loras": loras if loras is not None else body.get("loras") or [],
                "init_image": (
                    {
                        "sha256": hashlib.sha256(
                            base64.b64decode(body["init_image"]["data_base64"])
                            if isinstance(body["init_image"], dict) and "data_base64" in body["init_image"]
                            else json.dumps(body["init_image"], sort_keys=True).encode()
                        ).hexdigest()
                    }
                    if body.get("init_image")
                    else None
                ),
            },
            "guard": {"enforcing_policy": body.get("enforcing_policy") or policy},
            "image": {"sha256": sha},
        }

    if records is not None:
        for rec in records:
            # Generated ids are gen1, gen2, ...: a seeded one among them would be replaced by the first generate.
            if re.fullmatch(r"gen\d+", str(rec["id"])):
                raise ValueError(f"seeded record id {rec['id']!r} collides with a generated one: name it otherwise")
            state["by_id"][rec["id"]] = rec

    app = FastAPI()

    @app.post("/generate/stream")
    async def generate(request: Request):
        calls.append("generate")
        body = await request.json()
        state["n"] += 1
        rid = f"gen{state['n']}"
        record = make_record(body, rid)
        state["by_id"][rid] = record
        state["last_body"] = body

        def events():
            yield f"event: complete\ndata: {json.dumps({'record': record})}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    @app.get("/image/{rid}")
    def get_image(rid: str):
        calls.append(f"image {rid}")
        return Response(picture, media_type="image/png")

    @app.get("/record/{rid}")
    def get_record(rid: str):
        calls.append(f"record {rid}")
        found = state["by_id"].get(rid)
        if found is None:
            return JSONResponse({"detail": "no such record"}, status_code=404)
        return found

    @app.get("/records")
    def list_records(outcome: str = "passed", page: int = 1, page_size: int = 50):
        calls.append("records")
        items = [r for r in state["by_id"].values() if r.get("outcome") == outcome]
        return {
            "records": items[(page - 1) * page_size : page * page_size],
            "total": len(items),
            "page": page,
            "page_size": page_size,
        }

    with live_server(app) as url:
        yield url, calls, state


def _jobs(assets: Path, url: str) -> SourceJobs:
    store = GuidedStore(assets)
    store.create("guide")
    return SourceJobs(
        store,
        SourceSettings(darkroom_url=url, policy="default"),
        ConsentStore(assets),
        darkroom=Darkroom(url, sleep=lambda _s: None),
    )


def _jobs_on(store: GuidedStore, url: str) -> SourceJobs:
    """Source jobs for a build that already exists, asking another darkroom."""
    return SourceJobs(
        store,
        SourceSettings(darkroom_url=url, policy="default"),
        ConsentStore(store.root.parent),
        darkroom=Darkroom(url, sleep=lambda _s: None),
    )


def test_a_seeded_record_may_not_take_a_generated_id() -> None:
    with (
        pytest.raises(ValueError, match="collides with a generated one"),
        fake_portrait_darkroom(records=[{"id": "gen1", "outcome": "passed"}]),
    ):
        pass


def test_upload_personal(tmp_path: Path) -> None:
    picture = png(32, 40)
    with fake_portrait_darkroom(image=picture) as (url, _calls, _state):
        jobs = _jobs(tmp_path / "assets", url)
        result = jobs.upload("guide", "c1", picture, kind="personal", source="my photo")
    assert result.standing == "passed"
    assert result.data["kind"] == "personal"
    assert result.outputs[0].name == "portrait"
    assert (jobs.store.path("guide", "candidates/c1/portrait.png")).read_bytes() == picture


def test_upload_synthetic_checks_record_sha(tmp_path: Path) -> None:
    picture = png(32, 40)
    sha = hashlib.sha256(picture).hexdigest()
    prior = {
        "id": "rec-syn",
        "outcome": "passed",
        "guard": {"enforcing_policy": "default"},
        "image": {"sha256": sha},
        "request": {"loras": [], "checkpoint": {"name": CHECKPOINT}, "final_prompt": "x", "seed": 1},
    }
    with fake_portrait_darkroom(image=picture, records=[prior]) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        result = jobs.upload("guide", "c1", picture, kind="synthetic", record_id="rec-syn")
        assert result.data["kind"] == "synthetic"
        with pytest.raises(SourceError, match="does not match"):
            jobs.upload("guide", "c2", png(8, 8), kind="synthetic", record_id="rec-syn")


def test_upload_synthetic_lora_refused(tmp_path: Path) -> None:
    picture = png(32, 40)
    sha = hashlib.sha256(picture).hexdigest()
    prior = {
        "id": "rec-lora",
        "outcome": "passed",
        "guard": {"enforcing_policy": "default"},
        "image": {"sha256": sha},
        "request": {
            "loras": [{"name": "char.safetensors"}],
            "checkpoint": {"name": CHECKPOINT},
            "final_prompt": "x",
            "seed": 1,
        },
    }
    with fake_portrait_darkroom(image=picture, records=[prior]) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        with pytest.raises(SourceError, match="personal, not synthetic"):
            jobs.upload("guide", "c1", picture, kind="synthetic", record_id="rec-lora")


@pytest.mark.parametrize(
    ("record", "why"),
    [
        (None, "no consent record for its release"),
        ({"subject": "B. Other"}, "its subject is not the person its release's consent record names"),
        ({"release_sha256": "cd" * 32}, "no consent record for its release"),
    ],
    ids=["no-record", "another-subject", "another-release"],
)
def test_upload_consented_needs_covering_record(tmp_path: Path, record: dict | None, why: str) -> None:
    """A consent record exists only for someone else, or under another release: it does not cover this upload, and
    nothing of the refused upload is kept. Once the record names this subject and release, the upload goes in."""
    assets = tmp_path / "assets"
    picture = png(32, 40)
    asked = {"kind": "consented", "subject": "A. Person", "release_sha256": "ab" * 32}
    with fake_portrait_darkroom(image=picture) as (url, _c, _s):
        jobs = _jobs(assets, url)
        if record is not None:
            write_consent(assets, **record)
        with pytest.raises(SourceError, match=re.escape(f"this portrait may not be used: {why}")):
            jobs.upload("guide", "c1", picture, **asked)
        assert not jobs.store.path("guide", "candidates/c1/portrait.png").exists()
        assert jobs.store.load("guide").get("source", "c1") is None
        if record is not None and "subject" in record:
            asked["subject"] = record["subject"]  # one record per release: upload as the subject it names
        else:
            write_consent(assets)  # A. Person, under release "ab" * 32
        result = jobs.upload("guide", "c1", picture, **asked)
    assert result.data["kind"] == "consented"


@pytest.mark.parametrize("release", ["not-a-hash", "ab" * 31, "AB" * 32 + "00"])
def test_upload_consented_with_a_malformed_release_hash_is_refused_not_a_crash(tmp_path: Path, release: str) -> None:
    """The caller's sha256 is checked as _consented() checks a stored one: a SourceError (422), never a raw
    ValidationError (500)."""
    picture = png(32, 40)
    with fake_portrait_darkroom(image=picture) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        with pytest.raises(SourceError, match="may not be used"):
            jobs.upload("guide", "c1", picture, kind="consented", subject="A. Person", release_sha256=release)


def test_a_source_whose_result_is_refused_leaves_the_recorded_portrait(tmp_path: Path, monkeypatch) -> None:
    """The portrait goes into place with its result (put), never before: a put that refuses leaves the file the
    record names as it was."""
    picture, other = png(32, 40), png(40, 48)
    with fake_portrait_darkroom(image=picture) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        jobs.upload("guide", "c1", picture, kind="personal")
        path = jobs.store.path("guide", "candidates/c1/portrait.png")
        before = path.read_bytes()

        def refuse(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            raise GuidedError("refused")

        monkeypatch.setattr(jobs.store, "put", refuse)
        with pytest.raises(GuidedError):
            jobs.upload("guide", "c1", other, kind="personal")
    assert path.read_bytes() == before


def test_upload_over_size_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from argus_mask import portraits as portraits_mod
    from argus_mask.editor import source as source_mod

    monkeypatch.setattr(portraits_mod, "MAX_PORTRAIT_BYTES", 20)
    monkeypatch.setattr(source_mod, "MAX_PORTRAIT_BYTES", 20)
    with fake_portrait_darkroom() as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        # the size check's own words, and nothing else's: a decode or format error does not pass for it
        with pytest.raises(SourceError, match=r"^send at most 0 MB$"):
            jobs.upload("guide", "c1", png(64, 80), kind="personal")


def test_pick_synthetic_and_lora_personal(tmp_path: Path) -> None:
    picture = png(32, 40)
    sha = hashlib.sha256(picture).hexdigest()
    syn = {
        "id": "pick-syn",
        "outcome": "passed",
        "guard": {"enforcing_policy": "default"},
        "image": {"sha256": sha},
        "request": {"loras": [], "checkpoint": {"name": CHECKPOINT}, "final_prompt": "p", "seed": 2},
        "darkroom_version": "0.4.0",
    }
    lora = {
        **syn,
        "id": "pick-lora",
        "request": {**syn["request"], "loras": [{"name": "x.safetensors"}]},
    }
    with fake_portrait_darkroom(image=picture, records=[syn, lora]) as (url, calls, _s):
        jobs = _jobs(tmp_path / "assets", url)
        syn_result = jobs.pick("guide", "c1", "pick-syn")
        assert syn_result.data["kind"] == "synthetic"
        lora_result = jobs.pick("guide", "c2", "pick-lora")
        assert lora_result.data["kind"] == "personal"
        assert "record pick-syn" in " ".join(calls)


@pytest.mark.parametrize("outcome", ["blocked", "failed", None])
def test_pick_and_synthetic_upload_need_a_passed_record(tmp_path: Path, outcome: str | None) -> None:
    """A record darkroom did not pass is no source, whatever else it says: check_source_record refuses it on both
    ways a record id comes in, so a refused generation is never kept as a clean synthetic or personal portrait."""
    picture = png(32, 40)
    record = {
        "id": "not-passed",
        "outcome": outcome,
        "outcome_reason": "guard verdict",
        "guard": {"enforcing_policy": "default"},
        "image": {"sha256": hashlib.sha256(picture).hexdigest()},
        "request": {"loras": [], "checkpoint": {"name": CHECKPOINT}, "final_prompt": "p", "seed": 2},
    }
    with fake_portrait_darkroom(image=picture, records=[record]) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        with pytest.raises(SourceError, match=f"darkroom record not-passed: {outcome}"):
            jobs.pick("guide", "c1", "not-passed")
        with pytest.raises(SourceError, match=f"darkroom record not-passed: {outcome}"):
            jobs.upload("guide", "c1", picture, kind="synthetic", record_id="not-passed")
        assert jobs.store.load("guide").get("source", "c1") is None


@pytest.mark.asyncio
async def test_generate_batch_writes_candidates(tmp_path: Path) -> None:
    picture = png(48, 60)
    with fake_portrait_darkroom(image=picture) as (url, calls, _s):
        jobs = _jobs(tmp_path / "assets", url)
        job = jobs.start_generate(
            "guide", age=30, hair="short dark", clothes="a crew-neck", style="character", seed_text="501-502"
        )
        await settle(job)
        assert job.state == "done"
        assert job.candidates == ["s501", "s502"]
        for cand in job.candidates:
            source = jobs.store.load("guide").get("source", cand)
            assert source is not None and source.standing == "passed"
            assert source.data["kind"] == "synthetic"
            assert source.seeds["generator"] in (501, 502)
        assert calls.count("generate") == 2


@pytest.mark.asyncio
async def test_generate_lora_refuses_synthetic(tmp_path: Path) -> None:
    picture = png(48, 60)
    with fake_portrait_darkroom(image=picture, loras=[{"name": "char.safetensors"}]) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        job = jobs.start_generate("guide", age=28, style="character", seed_text="7")
        await settle(job)
        assert job.state == "failed"
        source = jobs.store.load("guide").get("source", "s7")
        assert source is not None and source.standing == "refused"
        assert "LoRA" in source.named("refused")


@pytest.mark.asyncio
async def test_restyle_never_raises_kind(tmp_path: Path) -> None:
    picture = png(48, 60)
    with fake_portrait_darkroom(image=picture) as (url, calls, state):
        jobs = _jobs(tmp_path / "assets", url)
        jobs.upload("guide", "c1", picture, kind="personal", source="a photo of me")
        job = jobs.start_restyle("guide", "c1", style="character", seed=99)
        await settle(job)
        assert job.state == "done"
        source = jobs.store.load("guide").get("source", "c1")
        assert source is not None
        assert source.data["kind"] == "personal"  # never raised to synthetic
        assert source.data["way"] == "restyle"
        assert source.data["source_sha256"] == hashlib.sha256(picture).hexdigest()
        assert state["last_body"].get("init_image") is not None
        assert "generate" in calls


@pytest.mark.asyncio
async def test_restyle_synthetic_stays_when_cleared(tmp_path: Path) -> None:
    picture = png(48, 60)
    with fake_portrait_darkroom(image=picture) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        # Seed a synthetic source the same way generate would.
        subject = subject_line(age=40, hair="grey")
        prompt = prompt_for(subject, "character")
        from argus_mask.editor.guided import Check, StepResult
        from argus_mask.editor.source import PORTRAIT

        kept = jobs.store.keep("guide", PORTRAIT, "candidates/c1/portrait.png", picture)
        jobs.store.put(
            "guide",
            StepResult(
                step="source",
                candidate="c1",
                checks=[Check(name="provenance", verdict="passed")],
                outputs=[kept],
                data={
                    "way": "generate",
                    "kind": "synthetic",
                    "source": "argus-darkroom record x",
                    "license": "Apache-2.0",
                    "subject": subject,
                    "prompt": prompt,
                },
            ),
        )
        job = jobs.start_restyle("guide", "c1", style="character", seed=3)
        await settle(job)
        assert job.state == "done"
        source = jobs.store.load("guide").get("source", "c1")
        # The restyle's own record cleared (no LoRA): the source is the restyle's, and it stays synthetic.
        assert source is not None and source.data["way"] == "restyle" and source.data["prior_kind"] == "synthetic"
        assert source.data["kind"] == "synthetic" and source.data["record_id"] == "gen1"


@pytest.mark.asyncio
async def test_restyle_synthetic_falls_to_personal_when_not_cleared(tmp_path: Path) -> None:
    """The counterpart: a restyle whose record names a LoRA does not clear, so the synthetic source becomes personal."""
    picture = png(48, 60)
    assets = tmp_path / "assets"
    with fake_portrait_darkroom(image=picture) as (url, _c, _s):
        jobs = _jobs(assets, url)
        job = jobs.start_generate("guide", age=40, hair="grey", style="character", seed_text="3")
        await settle(job)
        assert jobs.store.load("guide").get("source", "s3").data["kind"] == "synthetic"
    with fake_portrait_darkroom(image=picture, loras=[{"name": "char.safetensors"}]) as (url, _c, _s):
        jobs = _jobs_on(jobs.store, url)
        job = jobs.start_restyle("guide", "s3", style="character", seed=4)
        await settle(job)
        assert job.state == "done"
        source = jobs.store.load("guide").get("source", "s3")
        assert source.data["way"] == "restyle" and source.data["prior_kind"] == "synthetic"
        assert source.data["kind"] == "personal"
        # The provenance is the new record's, LoRA and all: never the old synthetic record's source string.
        assert source.data["source"] == f"argus-darkroom record {source.data['record_id']}"
        assert source.data["generator"]["seed"] == 4
        assert [t.name for t in source.tools] == ["argus-darkroom"]


@pytest.mark.asyncio
async def test_a_refused_retry_of_a_seed_keeps_the_source_it_made_before(tmp_path: Path) -> None:
    """Candidate ids come from the seed: asking a seed again is a retry, and darkroom refusing it this time must not
    put a refusal over the passed portrait's record (the file would stay, its provenance lost)."""
    picture = png(48, 60)
    with fake_portrait_darkroom(image=picture) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        job = jobs.start_generate("guide", age=28, style="character", seed_text="7")
        await settle(job)
        before = jobs.store.load("guide").get("source", "s7")
        assert before is not None and before.standing == "passed"
    with fake_portrait_darkroom(image=picture, loras=[{"name": "char.safetensors"}]) as (url, _c, _s):
        jobs = _jobs_on(jobs.store, url)
        job = jobs.start_generate("guide", age=28, style="character", seed_text="7")
        await settle(job)
        assert job.state == "failed" and "LoRA" in (job.error or "")  # the refusal is reported
        assert jobs.store.load("guide").get("source", "s7") == before  # but the passed source is still recorded
    with fake_portrait_darkroom(image=picture, loras=[{"name": "char.safetensors"}]) as (url, _c, _s):
        jobs = _jobs_on(jobs.store, url)
        job = jobs.start_generate("guide", age=28, style="character", seed_text="8")
        await settle(job)
        assert jobs.store.load("guide").get("source", "s8").standing == "refused"  # a new seed's refusal is kept


def test_editor_routes(tmp_path: Path) -> None:
    picture = png(32, 40)
    sha = hashlib.sha256(picture).hexdigest()
    prior = {
        "id": "via-api",
        "outcome": "passed",
        "guard": {"enforcing_policy": "default"},
        "image": {"sha256": sha},
        "request": {"loras": [], "checkpoint": {"name": CHECKPOINT}, "final_prompt": "p", "seed": 1},
        "darkroom_version": "0.4.0",
    }
    with fake_portrait_darkroom(image=picture, records=[prior]) as (url, _c, _s):
        assets = tmp_path / "assets"
        store = GuidedStore(assets)
        consents = ConsentStore(assets)
        source = SourceJobs(
            store,
            SourceSettings(darkroom_url=url),
            consents,
            darkroom=Darkroom(url, sleep=lambda _s: None),
        )
        app = create_editor_app(
            Settings(assets_dir=assets, driver="energy"),
            EditorSettings(),
            source=source,
        )
        with TestClient(app) as client:
            created = client.post("/guided", json={"id": "guide", "name": "Test"})
            assert created.status_code == 200
            assert created.json()["id"] == "guide"
            listed = client.get("/guided").json()
            assert listed["source"]["ready"] is True
            assert "character" in listed["styles"]

            records = client.get("/guided/darkroom/records").json()
            assert any(r["id"] == "via-api" for r in records["records"])

            picked = client.post("/guided/guide/candidates/c1/source/pick", json={"record_id": "via-api"})
            assert picked.status_code == 200
            assert picked.json()["data"]["kind"] == "synthetic"

            upload = client.post(
                "/guided/guide/candidates/c2/source/upload",
                files={"file": ("face.png", picture, "image/png")},
                data={"kind": "personal", "source": "mine"},
            )
            assert upload.status_code == 200
            assert upload.json()["data"]["kind"] == "personal"

            gen = client.post(
                "/guided/guide/source/generate",
                json={"age": 32, "hair": "red", "seeds": "10", "style": "character"},
            )
            assert gen.status_code == 200
            job = gen.json()
            for _ in range(100):
                job = client.get(f"/guided/guide/jobs/{job['id']}").json()
                if job["state"] not in ("queued", "running"):
                    break
                time.sleep(0.02)
            assert job["state"] == "done"
            assert "s10" in job["candidates"]

            restyle = client.post("/guided/guide/candidates/c2/source/restyle", json={"style": "character", "seed": 5})
            assert restyle.status_code == 200
            job = restyle.json()
            for _ in range(100):
                job = client.get(f"/guided/guide/jobs/{job['id']}").json()
                if job["state"] not in ("queued", "running"):
                    break
                time.sleep(0.02)
            assert job["state"] == "done"
            view = client.get("/guided/guide").json()
            kinds = {r["candidate"]: r["data"]["kind"] for r in view["results"] if r["step"] == "source"}
            assert kinds["c2"] == "personal"  # restyle did not raise


def test_source_never_imports_a_gpu_lease() -> None:
    """Must never: a LAM lease is held around darkroom (#178 / #155). Darkroom leases for itself.

    Not in source.py, by any form of import, and not in any argus_mask module it imports, however deep."""
    import ast

    seen, found = _walk_leases("argus_mask.editor.source", Path(__file__).resolve().parents[1] / "src")
    assert "argus_mask.portraits" in seen and "argus_mask.editor.guided" in seen  # the walk does go through
    assert {"argus_mask", "argus_mask.editor"} <= seen  # and through the packages importing it runs first
    assert not found, found
    # Every way of importing one is seen, static or dynamic.
    for line in ("import argus_mask.gpu", "import argus_mask.lam.lease as x", "from .. import gpu", "from ..lam import lease",
                 "from argus_mask.gpu import lease", "from argus_cortex.gpu import GpuCoordinator",
                 "importlib.import_module('argus_mask.gpu')", "import_module('.lease', 'argus_mask.lam')",
                 "__import__('argus_cortex.gpu')", "importlib.import_module(name)",
                 "importlib.util.spec_from_file_location('x', 'src/argus_mask/lam/lease.py')"):  # fmt: skip
        assert _leases(ast.parse(line), "argus_mask.editor"), line
    assert not _leases(ast.parse("importlib.import_module('json')"), "argus_mask.editor")
    # The relative forms resolve to the lease modules they name, not to a sibling that happens to share a word.
    assert "argus_mask.gpu" in _imports(ast.parse("from .. import gpu"), "argus_mask.editor")
    assert "argus_mask.lam.lease" in _imports(ast.parse("from ..lam import lease"), "argus_mask.editor")


# Each dynamic import, and the arguments that name what it loads: (position, keyword). The first is required; a
# later one left out is fine (spec_from_file_location's location), but one that is given must be a literal.
_DYNAMIC = {
    "import_module": ((0, "name"),),
    "__import__": ((0, "name"),),
    "run_module": ((0, "mod_name"),),
    "run_path": ((0, "path_name"),),
    "spec_from_file_location": ((0, "name"), (1, "location")),
    "SourceFileLoader": ((0, "fullname"), (1, "path")),
}


def _argument(call, at: int, keyword: str):  # noqa: ANN001, ANN202 - ast nodes
    """*call*'s argument at position *at* or by *keyword*; None if it is not given."""
    if at < len(call.args):
        return call.args[at]
    return next((k.value for k in call.keywords if k.arg == keyword), None)


def _literal(node) -> str | None:  # noqa: ANN001 - an ast node
    import ast

    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _imports(tree, package: str) -> set[str]:  # noqa: ANN001
    """Every module name *tree* imports, relative ones resolved against *package*, dynamic ones by the arguments that
    name what they load; ``<dynamic>`` for a dynamic import whose name is not a literal (which could be anything).
    ``import_module``'s anchor package only resolves a relative name: it is not itself imported. Importing a module
    by name imports each package above it first, so ``import a.b.c`` imports ``a``, ``a.b`` and ``a.b.c``."""
    import ast
    import importlib.util

    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {p for name in node.names for p in _with_parents(name.name)}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                try:
                    base = importlib.util.resolve_name("." * node.level + base, package)
                except (ImportError, ValueError):
                    # More dots than the package has, or no package: the name cannot be resolved. Record it and
                    # keep scanning, so one such import does not abort the audit.
                    imported.add("<dynamic>")
                    continue
            imported |= _with_parents(base) | {f"{base}.{name.name}" for name in node.names}
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            for i, (at, keyword) in enumerate(_DYNAMIC.get(name, ())):
                arg = _argument(node, at, keyword)
                if arg is None and i > 0:
                    continue
                word = _literal(arg)
                if word is not None and word.startswith("."):
                    anchor = _argument(node, 1, "package") if name == "import_module" else None
                    anchor_name = package if anchor is None else _literal(anchor)
                    try:
                        word = None if anchor_name is None else importlib.util.resolve_name(word, anchor_name)
                    except (ImportError, ValueError):
                        word = None
                if word is None:
                    imported.add("<dynamic>")
                elif name in _BY_MODULE_NAME:
                    imported |= _with_parents(word)
                else:
                    imported.add(word.removesuffix(".py").replace("/", "."))
    return imported


# The dynamic imports that load a module by its dotted name, and so each package above it too.
_BY_MODULE_NAME = {"import_module", "__import__", "run_module"}


def _with_parents(module: str) -> set[str]:
    """*module* and each package above it: ``a.b.c`` is ``a``, ``a.b`` and ``a.b.c``."""
    parts = module.split(".")
    return {".".join(parts[:i]) for i in range(1, len(parts) + 1)}


def _walk_leases(start: str, src: Path) -> tuple[set[str], dict[str, set[str]]]:
    """Every argus_mask module importing *start* runs, under *src*, and the leases any of them imports. Importing a
    module runs each package above it first (``argus_mask/__init__.py``, ...), so those are walked too."""
    import ast

    seen: set[str] = set()
    found: dict[str, set[str]] = {}
    todo = [start]
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        # A regular package shadows a module file of the same name, as the import system's lookup does.
        path = src / module.replace(".", "/") / "__init__.py"
        if not path.is_file():
            path = src / (module.replace(".", "/") + ".py")
            if not path.is_file():
                continue
        seen.add(module)
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if hits := _leases(tree, package):
            found[module] = hits
        todo += [module.rsplit(".", i)[0] for i in range(1, module.count(".") + 1)]
        todo += [m for m in _imports(tree, package) if m == "argus_mask" or m.startswith("argus_mask.")]
    return seen, found


def test_the_lease_walk_reads_the_packages_above_each_module(tmp_path: Path) -> None:
    """A lease imported in a parent package's ``__init__.py`` is held by anything importing the module below it."""
    (tmp_path / "argus_mask" / "editor").mkdir(parents=True)
    (tmp_path / "argus_mask" / "__init__.py").write_text("")
    (tmp_path / "argus_mask" / "editor" / "__init__.py").write_text("from argus_mask.gpu import lease\n")
    (tmp_path / "argus_mask" / "editor" / "source.py").write_text("import json\n")
    seen, found = _walk_leases("argus_mask.editor.source", tmp_path)
    assert {"argus_mask", "argus_mask.editor", "argus_mask.editor.source"} <= seen
    assert "argus_mask.editor" in found


def test_a_dynamic_import_is_named_by_its_module_argument_only() -> None:
    import ast

    # A name that is not a literal could be anything, whatever literal sits beside it; the anchor is not an import.
    assert _imports(ast.parse("importlib.import_module(name, 'argus_mask')"), "argus_mask.editor") == {"<dynamic>"}
    assert _imports(ast.parse("import_module(name=n, package='argus_mask')"), "argus_mask.editor") == {"<dynamic>"}
    assert _imports(ast.parse("import_module('.x', 'pkg')"), "argus_mask.editor") == {"pkg", "pkg.x"}
    assert _imports(ast.parse("import_module('.x', anchor)"), "argus_mask.editor") == {"<dynamic>"}
    assert _imports(ast.parse("import_module(*args)"), "argus_mask.editor") == {"<dynamic>"}
    loader = "spec_from_file_location('x', where)"
    assert _imports(ast.parse(loader), "argus_mask.editor") == {"x", "<dynamic>"}


def test_a_relative_import_past_the_package_is_recorded_and_the_scan_goes_on() -> None:
    import ast

    package = "argus_mask.editor"
    assert _imports(ast.parse("from ....x import y"), package) == {"<dynamic>"}
    assert _imports(ast.parse("from . import y"), "") == {"<dynamic>"}
    assert _imports(ast.parse("from ....x import y\nimport a.b"), package) == {"<dynamic>", "a", "a.b"}
    assert _imports(ast.parse("import_module('....x')"), package) == {"<dynamic>"}
    assert _imports(ast.parse("import_module('.x', '')"), package) == {"<dynamic>"}


def test_an_import_names_each_package_it_runs_on_the_way() -> None:
    """``import a.b.c`` runs ``a`` and ``a.b`` first, by any form of import: a lease package above a module is seen."""
    import ast

    package = "argus_mask.editor"
    assert _imports(ast.parse("import a.b.c"), package) == {"a", "a.b", "a.b.c"}
    assert _imports(ast.parse("from a.b import c"), package) == {"a", "a.b", "a.b.c"}
    assert _imports(ast.parse("from ..x import y"), package) == {"argus_mask", "argus_mask.x", "argus_mask.x.y"}
    assert _imports(ast.parse("importlib.import_module('a.b')"), package) == {"a", "a.b"}
    assert _imports(ast.parse("__import__('a.b.c')"), package) == {"a", "a.b", "a.b.c"}
    assert _leases(ast.parse("import argus_mask.lam.lease.part"), package)
    assert _leases(ast.parse("importlib.import_module('argus_mask.lam.lease.part')"), package)


def _leases(tree, package: str = "argus_mask.editor") -> set[str]:  # noqa: ANN001
    """The GPU leases a module imports, by any form of import (and any import that cannot be read)."""
    return {
        m
        for m in _imports(tree, package)
        if m == "<dynamic>" or "gpu" in m or m.split(".")[-1] == "lease" or "LAM_HEAD" in m
    }


def test_the_lease_walk_reads_the_package_a_module_file_of_the_same_name_would_shadow(tmp_path: Path) -> None:
    pkg = tmp_path / "argus_mask"
    (pkg / "dup").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "dup" / "__init__.py").write_text("from argus_mask import gpu\n")  # what Python imports
    (pkg / "dup.py").write_text("")  # what it never loads
    _seen, found = _walk_leases("argus_mask.dup", tmp_path)
    assert "argus_mask.dup" in found


# ---- restyle: never on another portrait, over its own input, or without the consent it needs ------------


async def _restyled(jobs: SourceJobs):  # noqa: ANN202
    import asyncio

    job = jobs.start_restyle("guide", "c1", style="character", seed=9)
    done, _ = await asyncio.wait({job.task}, timeout=30)
    assert done
    await asyncio.sleep(0)
    return job


def _portrait_of(result) -> bytes:  # noqa: ANN001
    return next(a for a in result.outputs if a.name == "portrait")


@pytest.mark.asyncio
async def test_a_restyle_keeps_the_portrait_it_was_made_from(tmp_path: Path) -> None:
    mine, theirs = png(48, 60), png(40, 50)
    with fake_portrait_darkroom(image=theirs) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        jobs.upload("guide", "c1", mine, kind="personal")
        job = await _restyled(jobs)
    assert job.state == "done"
    source = jobs.store.load("guide").get("source", "c1")
    (before,) = source.inputs
    assert jobs.store.path("guide", before.file).read_bytes() == mine
    assert hashlib.sha256(mine).hexdigest() == before.sha256
    assert jobs.store.path("guide", _portrait_of(source).file).read_bytes() == theirs


@pytest.mark.asyncio
async def test_a_queued_restyle_never_takes_another_portrait(tmp_path: Path) -> None:
    import asyncio

    with fake_portrait_darkroom(image=png(48, 60)) as (url, calls, _s):
        jobs = _jobs(tmp_path / "assets", url)
        jobs.upload("guide", "c1", png(32, 40), kind="personal", source="first")
        async with jobs._one:  # a generate job is running
            job = jobs.start_restyle("guide", "c1", style="character", seed=9)
            await asyncio.sleep(0.05)
            jobs.upload("guide", "c1", png(24, 30), kind="personal", source="second")
        await asyncio.wait({job.task}, timeout=30)
    assert job.state == "failed" and "changed" in job.error
    assert "generate" not in calls
    assert jobs.store.load("guide").get("source", "c1").data["source"] == "second"


@pytest.mark.asyncio
async def test_a_restyle_that_fails_leaves_the_source_as_it_was(tmp_path: Path) -> None:
    with fake_portrait_darkroom(outcome="blocked", image=png(48, 60)) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        before = jobs.upload("guide", "c1", png(32, 40), kind="personal")
        job = await _restyled(jobs)
        assert job.state == "failed" and "restyle failed" in job.error
        assert jobs.store.load("guide").get("source", "c1") == before
    jobs.darkroom = Darkroom("http://127.0.0.1:9", sleep=lambda _s: None)
    job = await _restyled(jobs)
    assert job.state == "failed"
    assert jobs.store.load("guide").get("source", "c1") == before


@pytest.mark.asyncio
async def test_a_restyle_needs_the_consent_to_cover_it_now(tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    with fake_portrait_darkroom(image=png(48, 60)) as (url, calls, _s):
        jobs = _jobs(assets, url)
        write_consent(assets)
        jobs.upload("guide", "c1", png(32, 40), kind="consented", subject="A. Person", release_sha256="ab" * 32)
        assert (await _restyled(jobs)).state == "done"
        asked = calls.count("generate")
        gone = Revocation(requested_on=TODAY, effective_on=TODAY, by="A. Person")
        jobs.consents.revoke("ab" * 32, gone)
        job = await _restyled(jobs)
    assert job.state == "failed" and "may not be used" in job.error
    assert calls.count("generate") == asked, "the person's picture went to darkroom"


def test_a_checkpoint_of_unknown_licence_is_a_source_error(tmp_path: Path) -> None:
    picture = png(32, 40)
    record = {
        "id": "odd",
        "outcome": "passed",
        "guard": {"enforcing_policy": "default"},
        "image": {"sha256": hashlib.sha256(picture).hexdigest()},
        "request": {"loras": [], "checkpoint": {"name": "nobody-knows.safetensors"}, "final_prompt": "p", "seed": 2},
    }
    with fake_portrait_darkroom(image=picture, records=[record]) as (url, _c, _s):
        jobs = _jobs(tmp_path / "assets", url)
        with pytest.raises(SourceError, match="licence is not known"):
            jobs.pick("guide", "c1", "odd")
        with pytest.raises(SourceError, match="licence is not known"):
            jobs.upload("guide", "c1", picture, kind="synthetic", record_id="odd")


# ---- a stopped job: its thread goes on to darkroom's reply, and writes nothing with it -------------------


class _HeldDarkroom:
    """Darkroom, held at ``generate`` until the test lets it answer."""

    def __init__(self, real: Darkroom) -> None:
        import threading

        self.real, self.asked, self.answer = real, threading.Event(), threading.Event()

    def generate(self, body: dict) -> dict:
        self.asked.set()
        assert self.answer.wait(30)
        return self.real.generate(body)

    def image(self, record_id: str) -> bytes:
        return self.real.image(record_id)


def _thread_ends(jobs: SourceJobs, name: str):  # noqa: ANN202
    """An event set when the job's thread leaves *name*, and what it raised there."""
    import threading

    ended, raised, inner = threading.Event(), [], getattr(jobs, name)

    def run(*args: object, **kwargs: object) -> object:
        try:
            return inner(*args, **kwargs)
        except Exception as exc:
            raised.append(exc)
            raise
        finally:
            ended.set()

    setattr(jobs, name, run)
    return ended, raised


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["restyle", "generate"])
async def test_a_stopped_job_writes_nothing_once_it_reads_as_stopped(tmp_path: Path, kind: str) -> None:
    import asyncio

    from argus_mask.editor.source import Stopped

    with fake_portrait_darkroom(image=png(48, 60)) as (url, calls, _s):
        jobs = _jobs(tmp_path / "assets", url)
        before = jobs.upload("guide", "c1", png(32, 40), kind="personal")
        held = jobs.darkroom = _HeldDarkroom(jobs.darkroom)
        ended, raised = _thread_ends(jobs, "_restyle_one" if kind == "restyle" else "_generate_one")
        if kind == "restyle":
            job = jobs.start_restyle("guide", "c1", style="character", seed=9)
        else:
            job = jobs.start_generate(
                "guide", age=30, hair="short dark", clothes="a crew-neck", style="character", seed_text="501-502"
            )
        assert await asyncio.to_thread(held.asked.wait, 30)
        await jobs.stop(job.id)
        assert job.state == "stopped"
        record = (jobs.store.root / "guide" / "build.json").read_bytes()
        pictures = set((jobs.store.root / "guide").rglob("*.png"))  # whichever kind: none may follow "stopped"
        held.answer.set()  # darkroom answers the thread nobody waits for
        assert await asyncio.to_thread(ended.wait, 30)
    assert calls.count("generate") == 1  # and a stopped batch asks for no further seed
    assert [type(exc) for exc in raised] == [Stopped]
    assert (jobs.store.root / "guide" / "build.json").read_bytes() == record
    assert jobs.store.load("guide").get("source", "c1") == before
    assert jobs.store.load("guide").candidates() == ["c1"]
    assert set((jobs.store.root / "guide").rglob("*.png")) == pictures
