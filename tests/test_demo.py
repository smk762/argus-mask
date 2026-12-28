"""The hosted demo (#118): the committed clips agree with their spec, the contract and the stock heads, and the
page's build pieces hold together. No network: the faces are not fetched here (demo/build.py does that)."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import re
import subprocess
import threading
from pathlib import Path

import pytest

from argus_mask.models import CLEARED_KINDS
from argus_mask.take import read_take

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"
SPEC = json.loads((DEMO / "clips.json").read_text(encoding="utf-8"))
INDEX = json.loads((DEMO / "clips" / "index.json").read_text(encoding="utf-8"))
BUILT_IN_SCENES = {"ftl", "garden", "lake"}  # viewer/backdrop.js SCENES: a plate of one's own is not in the demo


def _build():
    spec = importlib.util.spec_from_file_location("demo_build", DEMO / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _lock(face: str) -> dict:
    return json.loads((ROOT / "scripts" / "stock_heads" / f"{face}.lock.json").read_text(encoding="utf-8"))


def test_every_clip_in_the_spec_is_a_cleared_stock_head_on_a_built_in_scene() -> None:
    ids = [c["id"] for c in SPEC["clips"]]
    assert len(set(ids)) == len(ids)
    for clip in SPEC["clips"]:
        manifest = _lock(clip["face"])["manifest"]
        assert manifest["provenance"]["kind"] in CLEARED_KINDS
        assert clip["framing"] == "head" or clip["framing"] in manifest.get("framings", {})
        assert clip["scene"] in BUILT_IN_SCENES
        assert clip["voice"].startswith("speaker:"), "a service's own speaker, never a clone"


def test_the_index_lists_every_clip_once_in_the_spec_order() -> None:
    order = [c["id"] for c in SPEC["clips"]]
    assert INDEX, "the demo has clips"
    assert order == INDEX, "every clip in the spec, once each, in its order"


@pytest.mark.parametrize("clip_id", INDEX)
def test_a_committed_clip_is_what_its_spec_says(clip_id: str) -> None:
    spec = next(c for c in SPEC["clips"] if c["id"] == clip_id)
    folder = DEMO / "clips" / clip_id
    meta = json.loads((folder / "clip.json").read_text(encoding="utf-8"))
    assert {k: meta[k] for k in ("face", "framing", "scene", "title")} == {
        k: spec[k] for k in ("face", "framing", "scene", "title")
    }
    assert [c["text"] for c in meta["captions"]] == spec["sentences"]
    spans = [(c["start_ms"], c["end_ms"]) for c in meta["captions"]]
    assert all(a < b for a, b in spans) and all(b1 <= a2 for (_, b1), (a2, _) in zip(spans, spans[1:], strict=False))
    assert spans[-1][1] <= meta["duration_ms"]
    header, frames, end = read_take(folder / "take.ndjson")
    assert header.face_id == spec["face"] and header.seed == spec["seed"] and header.fps == SPEC["fps"]
    assert header.driver.name == "a2f", "the published clips are Audio2Face's, not the energy stand-in"
    assert end is not None and end.frames == len(frames) == meta["frames"] and end.duration_ms == meta["duration_ms"]
    assert any(f.cue for f in frames), "the frames carry their cues, for the gestures"
    assert (folder / "audio.m4a").stat().st_size > 10_000
    assert meta["made_with"]["voice"] == spec["voice"].removeprefix("speaker:")
    # The face rests as its lock says (a splat head's set is fitted to its portrait), else on the default.
    lock_rest = _lock(spec["face"]).get("rest")
    if lock_rest:
        assert meta["rest"] == {"name": lock_rest["name"], "weights": lock_rest["weights"], "life": 1.0}
    else:
        assert meta["rest"]["name"] == "warm"
    assert set(p.name for p in folder.iterdir()) == {"clip.json", "take.ndjson", "audio.m4a"}


def test_the_page_pastes_the_strip_and_allows_its_import_map_by_hash() -> None:
    build = _build()
    page = (DEMO / "index.html").read_text(encoding="utf-8")
    assert build.MARKER in page and 'data-dh-site="mask"' in page
    assert build.strip_html().startswith('<nav class="dh-strip"') and build.strip_html().endswith("</nav>")
    importmap = re.search(r'<script type="importmap">(.*?)</script>', page, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(importmap.encode()).digest()).decode()
    policy = build.csp(page)
    # The splat renderer's sort worker compiles WebAssembly (#126): 'wasm-unsafe-eval' allows that and no eval().
    assert f"'sha256-{digest}'" in policy and "'wasm-unsafe-eval'" in policy
    assert "unsafe" not in policy.replace("'wasm-unsafe-eval'", ""), "no unsafe-eval, no unsafe-inline"
    assert not re.search(r"<script(?![^>]*\bsrc=)(?![^>]*importmap)[^>]*>", page), "no other inline script"


# ---- /docs/ (#123) ---------------------------------------------------------------------------------------------


def _clips() -> list[dict]:
    return [json.loads((DEMO / "clips" / i / "clip.json").read_text(encoding="utf-8")) for i in INDEX]


async def test_recording_a_clip_gives_the_driver_the_a2f_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Audio2Face server refuses a stream without its token, so the recorder must pass the configured one."""
    spec = importlib.util.spec_from_file_location("demo_make_clips", DEMO / "make_clips.py")
    recorder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recorder)

    class Built(Exception):
        pass

    async def speak(*_: object) -> tuple[None, int, list]:
        return None, 24000, []

    def build_driver(name: str, **options: str) -> None:
        raise Built(name, options)

    monkeypatch.setattr(recorder, "HERE", tmp_path)
    monkeypatch.setattr(recorder, "speak", speak)
    monkeypatch.setattr(recorder, "build_driver", build_driver)
    monkeypatch.setenv("ARGUS_MASK_A2F_TOKEN", "s3cret")
    with pytest.raises(Built) as built:
        await recorder.make(SPEC, SPEC["clips"][0], "a2f", "http://127.0.0.1:9", "http://127.0.0.1:9", "v0")
    assert built.value.args == ("a2f", {"a2f_url": "http://127.0.0.1:9", "a2f_token": "s3cret"})


def _has_commit(commit: str) -> bool:
    return (
        subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{commit}^{{commit}}"], check=False).returncode == 0
    )  # noqa: S603, S607


@pytest.fixture(scope="module")
def docs_site(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict]:
    """The docs pages, built without clips: the clips' drift check needs history a shallow CI clone lacks."""
    build = _build()
    out = tmp_path_factory.mktemp("site")
    return out, build.docs_page.build(out, build.shell, [], env={})


def test_the_docs_are_every_public_doc_recorded_by_commit_and_sha256(docs_site: tuple[Path, dict]) -> None:
    out, record = docs_site
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)  # noqa: S603, S607
    assert record["commit"] == head.stdout.strip() and record["repo"] == "smk762/argus-mask"
    private = {"claude.md", "agents.md", "spec.md", "todo.md"}
    public = {f"docs/{p.name}" for p in (ROOT / "docs").glob("*.md") if p.name.lower() not in private}
    assert set(record["docs"]) == {"README.md", *public}
    assert not private & {Path(p).name.lower() for p in record["docs"]}, "agent and planning files never go out"
    for path, digest in record["docs"].items():
        held = subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "blob", f"HEAD:{path}"], capture_output=True, check=True
        )  # noqa: S603, S607
        assert hashlib.sha256(held.stdout).hexdigest() == digest
    for path, digest in record["images"].items():
        assert hashlib.sha256((out / "docs" / "files" / path).read_bytes()).hexdigest() == digest
    assert json.loads((out / "docs" / "sources.json").read_text(encoding="utf-8")) == record
    assert (out / "docs" / "index.html").is_file() and (out / "docs" / "consent" / "index.html").is_file()


def test_a_docs_page_is_csp_neutral_and_links_stay_on_site(docs_site: tuple[Path, dict]) -> None:
    out, record = docs_site
    for page in (out / "docs").rglob("index.html"):
        text = page.read_text(encoding="utf-8")
        assert re.findall(r"<script[^>]*>", text) == ['<script src="/vendor/dh/dh-theme.js">'], page
        assert " style=" not in text and "<style" not in text, page
        assert not re.search(r'<img[^>]+src="(?!/docs/files/)', text), "images are copied in, never hot-linked"
        assert "&lt;picture" not in text and "&lt;!--" not in text, "raw HTML blocks are dropped, not shown"
        assert f"@ <code>{record['commit'][:7]}</code>" in text and "pypi.org/project/argus-mask/" in text
        assert "/blob/main/" not in text, "the repo's own files are linked at the imported commit"
    readme = (out / "docs" / "index.html").read_text(encoding="utf-8")
    assert 'id="hosted-demo"' in readme and 'href="/docs/consent/' in readme


def test_the_opsec_gate_refuses_and_never_echoes_the_denylist() -> None:
    docs = _build().docs_page
    text = (
        "see 192.168.200.5 and /home/someone/x\nmail ops@example.com about Mithril\nfine: docs/media/a.jpg, 127.0.0.1"
    )
    hits = docs.opsec_hits(text, ["mithril"])
    assert sorted((n, kind) for n, kind, _ in hits) == [
        (1, "home directory path"),
        (1, "private IPv4 address"),
        (2, "denylisted term"),
        (2, "email address"),
    ]
    assert "Mithril" not in str(hits) and "mithril" not in str(hits)
    with pytest.raises(docs.Refused, match="opsec gate refused"):
        docs.gate("x.md", text, [])
    assert docs.denylist({"OPSEC_DENYLIST": "a, b\nc"}) == ["a", "b", "c"]


def test_a_git_call_that_hangs_refuses_the_build_instead_of_hanging_it(monkeypatch: pytest.MonkeyPatch) -> None:
    docs = _build().docs_page

    def hang(command: list[str], **kwargs: object) -> None:
        assert kwargs.get("timeout"), f"{command} is waited on with no timeout"
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(docs.subprocess, "run", hang)
    with pytest.raises(docs.Refused, match="git rev-parse HEAD did not answer"):
        docs.git("rev-parse", "HEAD")
    with pytest.raises(docs.Refused, match="did not answer"):
        docs.committed("0" * 40, "README.md")


def test_agent_and_planning_files_never_go_out_from_docs_either(tmp_path: Path) -> None:
    docs = _build().docs_page
    (tmp_path / "docs").mkdir()
    for name in ("consent.md", "spec.md", "AGENTS.md", "CLAUDE.md", "TODO.md"):
        (tmp_path / "docs" / name).write_text("x", encoding="utf-8")
    assert docs.public_docs(tmp_path) == ("README.md", "docs/consent.md")


def test_a_denylisted_term_is_withheld_from_a_pattern_hit_too() -> None:
    docs = _build().docs_page
    hits = docs.opsec_hits("ask ops@mithril.example or 10.1.2.3\nfine", ["mithril", "10.1.2.3"])
    assert sorted(kind for _, kind, _ in hits) == [
        "denylisted term",
        "denylisted term",
        "email address",
        "private IPv4 address",
    ]
    assert "mithril" not in str(hits).lower() and "10.1.2.3" not in str(hits)


def test_a_denylisted_term_is_found_on_its_own_line_whatever_the_case_mapping() -> None:
    """'İ' lowercases to two code points: offsets from a lowercased copy would land lines too far down."""
    docs = _build().docs_page
    hits = docs.opsec_hits("İİİİİİİİİİİİmithril\n\n\n\n\nend", ["Mithril"])
    assert hits == [(1, "denylisted term", "(withheld)")]


def test_an_empty_denylist_term_matches_nothing_and_ends() -> None:
    docs = _build().docs_page

    # In a thread with a deadline, whatever the search does with the term: a regression fails, never hangs the suite.
    found: list = []
    search = threading.Thread(target=lambda: found.append(docs.opsec_hits("nothing to see", ["", "  "])), daemon=True)
    search.start()
    search.join(5)
    assert not search.is_alive(), "the search for an empty term never ends"
    assert found == [[]]


def test_a_doc_cannot_publish_a_file_from_outside_the_repo() -> None:
    docs = _build().docs_page
    raw = "https://raw.githubusercontent.com/smk762/argus-mask/dev/"
    for src in ("/etc/passwd", "../../etc/passwd", f"{raw}../../etc/passwd", f"{raw}/etc/passwd"):
        with pytest.raises(docs.Refused, match="outside the repo"):
            docs.Doc("docs/x.md", f"# X\n\n![leak]({src})\n", "0" * 40)
    shown = docs.Doc("docs/x.md", "# X\n\n![ok](../README.md) ![badge](https://example.com/b.svg)\n", "0" * 40)
    assert shown.images == {"/docs/files/README.md": "README.md"}


def test_versions_and_clip_commits_read_as_hatch_and_git_do() -> None:
    docs = _build().docs_page
    assert docs.version_from_describe("v0.2.0-65-g1cdb94f") == "0.2.1.dev65+g1cdb94f"
    assert docs.version_from_describe("v0.3.0-0-gabcdef1") == "0.3.0"
    assert docs.clip_commit("v0.2.0-56-g0c6a9ec") == "0c6a9ec"
    with pytest.raises(docs.Refused, match="uncommitted"):
        docs.clip_commit("v0.2.0-56-g0c6a9ec-dirty")


def test_the_committed_clips_were_made_by_the_engine_at_head() -> None:
    clips = _clips()
    docs = _build().docs_page
    if not all(_has_commit(docs.clip_commit(c["made_with"]["argus_mask"])) for c in clips):
        pytest.skip("a shallow clone: the clips' commits are not here (the deploy fetches the full history)")
    made = docs.clip_drift(clips)
    assert set(made) == set(INDEX)


def test_the_site_has_a_real_404_and_the_demo_links_its_docs() -> None:
    build = _build()
    page = build.shell("Not found · Argus Mask", build.NOT_FOUND)
    assert 'href="/docs/"' in page and re.findall(r"<script[^>]*>", page) == ['<script src="/vendor/dh/dh-theme.js">']
    demo = (DEMO / "index.html").read_text(encoding="utf-8")
    assert 'href="docs/"' in demo and 'id="made-line"' in demo


def test_the_clip_spec_names_no_private_host() -> None:
    """clips.json is public: the TTS service's address comes from --tts-url or ARGUS_MASK_TTS_URL instead."""
    docs = _build().docs_page
    assert "tts_url" not in SPEC
    assert docs.opsec_hits((DEMO / "clips.json").read_text(encoding="utf-8"), []) == []


def test_the_docs_are_the_commits_whatever_the_working_tree_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _build().docs_page
    root, out = tmp_path / "repo", tmp_path / "out"
    root.mkdir()
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    (root / "README.md").write_text("# Committed\n\n![x](a.png)\n")
    (root / "a.png").write_bytes(b"committed")
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"], ["tag", "v0.1.0"]):
        subprocess.run([*git, *args], check=True)  # noqa: S603
    (root / "README.md").write_text("# Edited\n\n![x](a.png)\n")
    (root / "a.png").write_bytes(b"edited")
    monkeypatch.setattr(docs, "ROOT", root)
    monkeypatch.setattr(docs, "DOCS", ("README.md",))
    record = docs.build(out, lambda title, body, **_: body, [], env={})
    page = (out / "docs" / "index.html").read_text()
    assert "Committed" in page and "Edited" not in page
    assert (out / "docs" / "files" / "a.png").read_bytes() == b"committed"
    assert record["images"] == {"a.png": hashlib.sha256(b"committed").hexdigest()}
    monkeypatch.setattr(docs, "DOCS", ("README.md", "new.md"))
    (root / "new.md").write_text("# New\n")
    with pytest.raises(docs.Refused, match="commit it"):
        docs.build(out, lambda title, body, **_: body, [], env={})


def test_every_page_but_the_404_carries_a_share_card(docs_site: tuple[Path, dict]) -> None:
    """Crawlers don't run JS: the Open Graph and Twitter tags are in the served HTML, each page with its own URL."""
    build = _build()
    out, _ = docs_site
    for page in out.glob("docs/**/index.html"):
        html = page.read_text(encoding="utf-8")
        path = "/" + page.parent.relative_to(out).as_posix() + "/"
        assert f'<meta property="og:url" content="{build.SITE}{path}">' in html
        assert '<meta name="twitter:card" content="summary_large_image">' in html
        assert f'<meta property="og:image" content="{build.SITE}/og.png">' in html
    demo = (DEMO / "index.html").read_text(encoding="utf-8")
    assert f'<meta property="og:image:alt" content="{build.attr(build.OG_ALT)}">' in demo
    assert '<meta name="twitter:card" content="summary_large_image">' in demo and (DEMO / "og.png").is_file()
    assert "og:" not in build.shell("Not found · Argus Mask", build.NOT_FOUND)


def test_every_page_names_its_canonical_url_and_the_sitemap_lists_just_those(docs_site: tuple[Path, dict]) -> None:
    """Without them Google files the pages as duplicates it picked no canonical for (#213)."""
    build = _build()
    docs, _ = docs_site
    demo = (DEMO / "index.html").read_text(encoding="utf-8")
    canonical = [demo, *(p.read_text(encoding="utf-8") for p in docs.glob("docs/**/index.html"))]
    links = [re.findall(r'<link rel="canonical" href="([^"]+)">', html) for html in canonical]
    assert all(len(found) == 1 for found in links) and links[0] == [f"{build.SITE}/"]
    assert f"{build.SITE}/docs/consent/" in sum(links, [])
    listed = re.findall(r"<loc>([^<]+)</loc>", build.sitemap(docs))
    assert sorted([*listed, f"{build.SITE}/"]) == sorted(sum(links, []))  # docs_site has no demo page of its own
    assert "canonical" not in build.shell("Not found · Argus Mask", build.NOT_FOUND)


def test_robots_allows_every_crawler_and_names_the_sitemap() -> None:
    from urllib.robotparser import RobotFileParser  # noqa: PLC0415

    build = _build()
    robots = RobotFileParser()
    robots.parse(build.ROBOTS.splitlines())
    assert robots.can_fetch("Googlebot", f"{build.SITE}/docs/")
    assert robots.site_maps() == [f"{build.SITE}/sitemap.xml"]


def test_the_pages_build_installs_the_cortex_range_the_package_pins() -> None:
    """pages.yml installs argus-cortex for demo/docs_page.py on its own, from demo/requirements.txt's hashed pin; the
    pinned version stays in pyproject.toml's range (#228)."""
    from packaging.specifiers import SpecifierSet  # noqa: PLC0415
    from packaging.version import Version  # noqa: PLC0415

    root = Path(__file__).resolve().parent.parent
    pinned = re.search(r'"argus-cortex(>=[^"]+)"', (root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pinned
    pages = (root / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    assert "argus-cortex" not in pages
    # A step that runs the hashed install, read as YAML: not a comment, nor a longer path that merely starts so.
    import yaml  # noqa: PLC0415

    steps = yaml.safe_load(pages)["jobs"]["deploy"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    install = r"(?m)^\s*python3 -m pip install --require-hashes --no-deps -r demo/requirements\.txt\s*$"
    installs = [i for i, run in enumerate(runs) if re.search(install, run)]
    builds = [i for i, run in enumerate(runs) if "demo/build.py" in run]
    assert installs and builds and installs[0] < builds[0], runs
    requirements = (root / "demo" / "requirements.txt").read_text(encoding="utf-8")
    version = re.search(r"(?m)^argus-cortex==(\S+)", requirements)
    assert version and Version(version.group(1)) in SpecifierSet(pinned.group(1))


@pytest.mark.parametrize("where", ["index", "lock"])
def test_a_name_from_a_committed_file_cannot_lead_the_build_out_of_its_folder(
    where: str, tmp_path: Path, monkeypatch
) -> None:
    build = _build()
    monkeypatch.setattr(build, "HERE", tmp_path / "demo")
    monkeypatch.setattr(build, "LOCKS", tmp_path / "locks")
    monkeypatch.setattr(build, "ROOT", tmp_path)
    out = tmp_path / "site" / "out"
    out.mkdir(parents=True)
    (tmp_path / "demo" / "clips").mkdir(parents=True)
    if where == "index":
        (tmp_path / "demo" / "outside").mkdir()
        (tmp_path / "demo" / "outside" / "clip.json").write_text("{}")
        (tmp_path / "demo" / "clips" / "index.json").write_text('["../outside"]')
        with pytest.raises(SystemExit, match="leads out"):
            build.copy_clips(out)
        assert not (out / "outside").exists()
    else:
        body = b"not this face's model"
        (tmp_path / "locks").mkdir()
        model = {"file": "../secret.glb", "sha256": hashlib.sha256(body).hexdigest()}
        (tmp_path / "locks" / "f.lock.json").write_text(json.dumps({"manifest": {"model": model}}))
        (tmp_path / "assets" / "f").mkdir(parents=True)
        (tmp_path / "assets" / "secret.glb").write_bytes(body)
        with pytest.raises(SystemExit, match="leads out"):
            build.faces_for([{"face": "f", "framing": "head"}], out, tmp_path / "assets")
        assert not (out / "faces" / "secret.glb").exists()


def test_make_clips_encode_passes_a_subprocess_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stalled ffmpeg or git child must not hang demo/make_clips.py forever."""
    spec = importlib.util.spec_from_file_location("demo_make_clips", DEMO / "make_clips.py")
    make_clips = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(make_clips)
    seen: list[dict] = []

    def fake_run(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        seen.append(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout="v0.0.0-0-gdeadbeef\n", stderr="")

    monkeypatch.setattr(make_clips.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(make_clips.subprocess, "run", fake_run)
    make_clips.encode(tmp_path / "in.wav", tmp_path / "out.m4a")
    assert make_clips.made_by() == "v0.0.0-0-gdeadbeef"
    assert len(seen) == 2
    assert all(isinstance(k.get("timeout"), (int, float)) and k["timeout"] > 0 for k in seen), seen


def test_docs_page_git_calls_pass_a_subprocess_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    docs = _build().docs_page
    seen: list[dict] = []

    def fake_run(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        seen.append(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout=b"ok" if "cat-file" in args[0] else "ok\n", stderr=b"")

    monkeypatch.setattr(docs.subprocess, "run", fake_run)
    assert docs.git("rev-parse", "HEAD") == "ok"
    assert docs.committed("abc", "README.md") == b"ok"
    assert len(seen) == 2
    assert all(isinstance(k.get("timeout"), (int, float)) and k["timeout"] > 0 for k in seen), seen


def test_demo_build_faces_for_passes_a_subprocess_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build = _build()
    seen: list[dict] = []
    locks = tmp_path / "locks"
    locks.mkdir()
    manifest = {"model": {"file": "head.glb", "sha256": "0" * 64}}
    (locks / "f.lock.json").write_text(json.dumps({"manifest": manifest}), encoding="utf-8")
    out = tmp_path / "out"
    (out / "faces" / "f").mkdir(parents=True)

    def fake_run(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        seen.append(kwargs)
        return subprocess.CompletedProcess(args[0], 0)

    monkeypatch.setattr(build, "LOCKS", locks)
    monkeypatch.setattr(build.subprocess, "run", fake_run)
    build.faces_for([{"face": "f", "framing": "head"}], out, None)
    assert len(seen) == 1
    assert isinstance(seen[0].get("timeout"), (int, float)) and seen[0]["timeout"] > 0, seen


def test_bombadil_looks_again_within_the_time_it_gives_the_page_to_settle() -> None:
    """A state is sampled only after an action. With a wait longer than the window none falls inside it, and a page
    that had settled long before the next look fails (the nightly of 2026-12-27: held 20 s by a resize)."""
    spec = (DEMO / "bombadil" / "spec.ts").read_text(encoding="utf-8")
    waits = re.search(r"linger\((\w+)\)\]\)\.when\(\(\) => !playInStep\(\)\)", spec)
    assert waits, "nothing waits while the play button is out of step"
    ms = waits.group(1)
    if not ms.isdigit():
        ms = re.search(rf"const {ms} = (\d+);", spec).group(1)
    windows = {name: float(s) for name, s in re.findall(r"eventually\((\w+)\)\.within\(([\d.]+), \"seconds\"\)", spec)}
    assert set(windows) == {"playInStep", "captionMatches"}
    # A CI runner took 1.8 s over a 1.2 s wait: room for several looks, each that much late.
    assert all(s * 1000 >= 3 * (int(ms) + 600) for s in windows.values()), (windows, ms)


def test_bombadil_scrubber_range_allows_zero_length_state() -> None:
    """An unloaded or zero-length scrubber (min === max) must not fail Bombadil's range invariant."""
    import shutil
    import subprocess

    spec = (DEMO / "bombadil" / "spec.ts").read_text(encoding="utf-8")
    found = re.search(
        r"export const scrubberStaysInRange = always\(\(\) => \{\n"
        r"  const s = page\.current\.scrub;\n"
        r"  return (.+);\n"
        r"\}\);",
        spec,
    )
    assert found, "scrubberStaysInRange is not a registered always() invariant"
    predicate = found.group(1)
    if shutil.which("node") is None:
        pytest.skip("needs node")
    script = (
        "const check = (s) => "
        + predicate
        + ";\n"
        + "const zeros = { min: 0, max: 0, value: 0 };\n"
        + "if (!check(null) || !check(zeros) || check({ min: 0, max: 1, value: 2 })) process.exit(1);\n"
    )
    subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
