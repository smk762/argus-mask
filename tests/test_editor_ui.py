"""An editor UI on another origin (docs/editor-ui.md): who may write, the viewer's modules, the exported pages."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from starlette.routing import WebSocketRoute
from starlette.testclient import TestClient
from typer.testing import CliRunner

from argus_mask.cli import app as cli
from argus_mask.config import ConfigError, EditorSettings, Settings
from argus_mask.editor.app import create_editor_app
from argus_mask.editor.ui import PAGE_DIR
from tests.test_player_js import _function

UI = "https://mask-editor.example.org"
VIEWER = PAGE_DIR.parent.parent / "viewer"
TOKEN = "t" * 32


def _client(tmp_path: Path, cfg: Settings | None = None, **editor) -> TestClient:
    (tmp_path / "assets").mkdir(exist_ok=True)
    ed = EditorSettings(blender_user=tmp_path / "b", recordings_dir=tmp_path / "r", voices_dir=tmp_path / "v", **editor)
    return TestClient(create_editor_app(cfg or Settings(assets_dir=tmp_path / "assets"), ed))


def _star(client: TestClient, **headers: str) -> int:
    """A write that changes nothing (the star is taken off a face with none): 204 where it is let through."""
    return client.put("/favourites/nobody", json={"on": False}, headers=headers).status_code


@pytest.fixture
def token(monkeypatch) -> dict[str, str]:
    monkeypatch.setenv("ARGUS_MASK_EDITOR_TOKEN", TOKEN)
    return {"Authorization": f"Bearer {TOKEN}"}


# ---- who may write ------------------------------------------------------------------------------------


def test_without_a_token_only_the_editors_own_pages_and_scripts_write(tmp_path) -> None:
    client = _client(tmp_path, ui_origins=(UI,))
    assert _star(client) == 204
    assert _star(client, host="127.0.0.1:8111", origin="http://127.0.0.1:8111") == 204
    assert client.get("/health").json()["api_token_required"] is False
    refused = client.put("/favourites/nobody", json={"on": False}, headers={"origin": UI})
    assert refused.status_code == 403 and "ARGUS_MASK_EDITOR_TOKEN" in refused.json()["detail"]
    assert refused.headers["access-control-allow-origin"] == UI  # so the UI can show the reason


def test_off_loopback_without_a_token_reads_work_and_no_write_does(tmp_path) -> None:
    client = _client(tmp_path, host="0.0.0.0")
    refused = client.put("/favourites/nobody", json={"on": False})
    assert refused.status_code == 503 and "ARGUS_MASK_EDITOR_TOKEN" in refused.json()["detail"]
    assert client.get("/saved").status_code == 200
    assert client.get("/health").json()["api_token_required"] is True


def test_with_a_token_every_write_needs_it_and_no_read_does(tmp_path, token) -> None:
    client = _client(tmp_path, ui_origins=(UI,))
    own = {"host": "127.0.0.1:8111", "origin": "http://127.0.0.1:8111"}
    for where in ({}, own, {"origin": UI}):
        assert _star(client, **where) == 401
        assert _star(client, **where, Authorization="Bearer wrong") == 401
        assert _star(client, **where, **token) == 204
        assert client.get("/saved", headers=where).status_code == 200
    assert client.get("/health").json()["api_token_required"] is True


def test_the_token_opens_nothing_to_an_origin_nobody_listed(tmp_path, token) -> None:
    client = _client(tmp_path, ui_origins=(UI,))
    for origin in ("https://evil.example", "http://mask-editor.example.org", UI + ".evil.example", "null"):
        assert _star(client, origin=origin, **token) == 403, origin
        assert "access-control-allow-origin" not in client.get("/saved", headers={"origin": origin}).headers


def test_the_token_does_not_lift_read_only(tmp_path, token) -> None:
    client = _client(tmp_path, Settings(assets_dir=tmp_path / "assets", read_only=True), ui_origins=(UI,))
    assert _star(client, origin=UI, **token) == 403


def test_every_write_route_needs_the_token(tmp_path, token) -> None:
    """Every HTTP write route and WebSocket route of the app, so one added later is caught."""
    client = _client(tmp_path)
    routes = [
        (m, r.path)
        for r in client.app.routes
        for m in (getattr(r, "methods", None) or ())
        if m not in ("GET", "HEAD", "OPTIONS")
    ]
    assert len(routes) > 30
    for method, path in routes:
        assert client.request(method, re.sub(r"\{[^}]+\}", "x", path)).status_code == 401, f"{method} {path}"
    ws_routes = [r.path for r in client.app.routes if isinstance(r, WebSocketRoute)]
    for path in ws_routes:
        with (
            pytest.raises(Exception),  # noqa: B017 - Starlette raises WebSocketDisconnect on 401/403
            client.websocket_connect(re.sub(r"\{[^}]+\}", "x", path)),
        ):
            pass


def test_a_listed_ui_passes_preflight_and_another_site_does_not(tmp_path) -> None:
    client = _client(tmp_path, ui_origins=(UI,))
    asks = {"access-control-request-method": "PUT", "access-control-request-headers": "authorization,content-type"}
    reply = client.options("/favourites/x", headers={"origin": UI, **asks})
    assert reply.status_code == 200 and reply.headers["access-control-allow-origin"] == UI
    assert "authorization" in reply.headers["access-control-allow-headers"].lower()
    assert client.options("/favourites/x", headers={"origin": "https://evil.example", **asks}).status_code == 400


def test_a_listed_ui_may_name_a_tts_service_and_another_site_may_not(tmp_path) -> None:
    client = _client(tmp_path, ui_origins=(UI,))
    ask = "/voices?tts=http://127.0.0.1:9/synthesise/stream"
    cross = {"sec-fetch-site": "cross-site"}
    assert client.get(ask, headers={"origin": UI, **cross}).status_code == 200
    assert client.get(ask, headers={"origin": "https://evil.example", **cross}).status_code == 403
    assert client.get(ask, headers=cross).status_code == 403


# ---- settings -----------------------------------------------------------------------------------------


def test_ui_origins_are_read_as_a_browser_writes_them(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_MASK_EDITOR_UI_ORIGINS", "https://Mask-Editor.example.org/, http://127.0.0.1:8200")
    assert EditorSettings.from_env().ui_origins == (UI, "http://127.0.0.1:8200")


@pytest.mark.parametrize(
    "bad", ["*", "https://*.example.org", "mask.example.org", "https://a.example/ui", "null", "http://a:b"]
)
def test_an_origin_that_is_not_one_stops_the_editor(monkeypatch, bad: str) -> None:
    monkeypatch.setenv("ARGUS_MASK_EDITOR_UI_ORIGINS", bad)
    with pytest.raises(ConfigError, match="ARGUS_MASK_EDITOR_UI_ORIGINS"):
        EditorSettings.from_env()


def test_the_pages_switch_is_a_flag_or_stops_the_editor(monkeypatch) -> None:
    assert EditorSettings.from_env().pages is True
    monkeypatch.setenv("ARGUS_MASK_EDITOR_PAGES", "0")
    assert EditorSettings.from_env().pages is False
    monkeypatch.setenv("ARGUS_MASK_EDITOR_PAGES", "nope")
    with pytest.raises(ConfigError, match="ARGUS_MASK_EDITOR_PAGES"):
        EditorSettings.from_env()


def test_an_api_only_editor_serves_the_api_and_the_viewers_modules_without_pages(tmp_path) -> None:
    client = _client(tmp_path, pages=False)
    assert client.get("/").status_code == client.get("/faces.html").status_code == 404
    assert client.get("/saved").status_code == client.get("/viewer/look.js").status_code == 200


# ---- the viewer's modules -----------------------------------------------------------------------------


_EXPORT_DECL = re.compile(r"^export\s+(?:async\s+)?(?:const|let|var|function\s*\*?|class)\s+(\w+)")


def _exports_in(source: str, name: str) -> list[str]:
    exports: list[str] = []
    for line in source.splitlines():
        if re.match(r"^export(?:\s|\{)", line):
            match = _EXPORT_DECL.match(line)
            assert match is not None, f"{name}: list this kind of export too: {line!r}"
            exports.append(match.group(1))
    return sorted(exports)


def _exports(name: str) -> list[str]:
    return _exports_in((VIEWER / name).read_text(encoding="utf-8"), name)


def _importmap(page: str, name: str) -> dict[str, str]:
    match = re.search(r'<script type="importmap">(.*?)</script>', page, re.DOTALL)
    assert match is not None, f'{name}: missing <script type="importmap">'
    return json.loads(match.group(1))["imports"]


def test_exports_handles_var_and_generators_and_rejects_unknown() -> None:
    src = "\n".join(
        [
            "export const a = 1;",
            "export let b = 2;",
            "export var c = 3;",
            "export function d() {}",
            "export function* e() {}",
            "export async function* f() {}",
            "export class G {}",
        ]
    )
    assert _exports_in(src, "sample.js") == ["G", "a", "b", "c", "d", "e", "f"]
    with pytest.raises(AssertionError, match="list this kind of export too"):
        _exports_in("export { a };", "sample.js")
    with pytest.raises(AssertionError, match="list this kind of export too"):
        _exports_in("export default 1;", "sample.js")


def test_importmap_handles_multiline_and_missing() -> None:
    page = '<script type="importmap">\n{\n  "imports": {\n    "a": "./viewer/a.js"\n  }\n}\n</script>'
    assert _importmap(page, "sample.html") == {"a": "./viewer/a.js"}
    with pytest.raises(AssertionError, match="missing"):
        _importmap("<html></html>", "sample.html")


def test_the_module_list_names_every_shared_module_and_what_it_exports() -> None:
    """A UI elsewhere imports by this list. An export that goes or changes meaning is a new major version."""
    listed = json.loads((VIEWER / "modules.json").read_text(encoding="utf-8"))
    shared = {p.name for p in VIEWER.glob("*.js")} - {"viewer.js"}  # the screen's own page
    assert listed["modules"] == {name: _exports(name) for name in sorted(shared)}
    for name in ("broadcast", "faces", "guided", "index"):  # the pages map the same libraries, under viewer/
        page = (PAGE_DIR / f"{name}.html").read_text(encoding="utf-8")
        used = _importmap(page, f"{name}.html")
        assert used == {k: v.replace("./", "./viewer/", 1) for k, v in listed["imports"].items()}, name


def test_a_listed_ui_may_import_every_module(tmp_path) -> None:
    client = _client(tmp_path, ui_origins=(UI,))
    listed = client.get("/viewer/modules.json").json()
    files = [*listed["modules"], *(v for v in listed["imports"].values() if v.endswith(".js"))]
    for file in files:
        reply = client.get(f"/viewer/{file.removeprefix('./')}", headers={"origin": UI})
        assert reply.status_code == 200, file
        assert reply.headers["content-type"].startswith("text/javascript")
        assert reply.headers["access-control-allow-origin"] == UI
        assert reply.headers["cache-control"] == "no-cache"  # asked again on each load: never an old module


# ---- the exported pages -------------------------------------------------------------------------------


def _export(out: Path, editor: str = "https://mask.example.org:8111"):  # noqa: ANN202 - click's Result
    return CliRunner().invoke(cli, ["editor-ui", str(out), "--editor", editor])


def test_the_exported_pages_work_with_the_editor_they_were_written_for(tmp_path) -> None:
    out = tmp_path / "site"
    assert _export(out, "https://old.example.org").exit_code == 0
    assert _export(out).exit_code == 0  # over an earlier copy
    base = "https://mask.example.org:8111"
    assert f'export const EDITOR = "{base}";' in (out / "config.js").read_text()
    assert {p.name for p in PAGE_DIR.iterdir()} == {p.name for p in out.iterdir()}
    for name in ("broadcast", "faces", "guided", "index"):
        page = (out / f"{name}.html").read_text()
        used = _importmap(page, f"{name}.html")
        assert used["./viewer/"] == f"{base}/viewer/" and all(v.startswith(f"{base}/viewer/") for v in used.values())


@pytest.mark.parametrize(
    "bad", ["mask:8111", "https://a.example/x", 'https://a"b', "file:///x", "https://u:p@a.example"]
)
def test_an_address_that_is_not_an_editors_is_refused(tmp_path, bad: str) -> None:
    result = _export(tmp_path / "site", bad)
    assert result.exit_code == 1 and not (tmp_path / "site").exists()


def test_an_export_never_writes_into_someone_elses_directory(tmp_path) -> None:
    (tmp_path / "notes.txt").write_text("mine")
    result = _export(tmp_path)
    assert result.exit_code == 1 and [p.name for p in tmp_path.iterdir()] == ["notes.txt"]


def test_no_page_reaches_past_the_configured_editor() -> None:
    """A path of the API goes through ``api()``, ``reach()`` or ``json()``: used bare, it would miss the editor when the
    pages are served elsewhere."""
    bare = re.compile(r"""(?:\bfetch\(|\b(?:src|href):\s*|\.(?:src|href)\s*=\s*)[`'"]/""")
    wrong = {p.name: found for p in PAGE_DIR.glob("*.js") if (found := bare.findall(p.read_text(encoding="utf-8")))}
    assert wrong == {}


# ---- the editor's page --------------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_rebuilding_a_face_that_was_only_exported_shows_the_new_preview() -> None:
    """The page's list of faces predates the build, and still says this one has no preview."""
    source = (PAGE_DIR / "editor.js").read_text(encoding="utf-8")
    heads = ("async function showFace(", "async function loadStarts(", "async function runBuild(")
    functions = "\n".join(_function(source, head) for head in heads)
    script = f"""
const nodes = {{}};
const $ = (id) => nodes[id] ??= {{ value: '', append() {{}}, replaceChildren() {{}} }};
const document = {{ querySelector: () => ({{}}) }};
const window = {{}};
const el = () => ({{}});
const store = {{ set() {{}} }};
const [building, meta, remember, renderHistory, schedule, showBefore, status] = Array(7).fill(() => {{}});
const live = () => false;
const current = () => ({{ id: 'ann', name: 'Ann' }});
const contentOf = JSON.stringify;
const modelUrl = (id, manifest, query) => `${{id}}?${{query}}`;
const loaded = [];
const stage = {{ host: {{}}, targets: new Map(), poseButtons() {{}}, load: async (url) => loaded.push(url) }};
let made = new Map(), builds = [], at = -1, formGen = 0, canBuild = true, detached = false;
let preset, built, shown, shownContent, failedContent, timer, again, submitted, busy;
let previewed = false;  // what the editor has on disk: an export, and a preview once it is built
const manifest = (sha256) => (
  {{ id: 'ann', name: 'Ann', model: {{ sha256, format: 'glb' }}, provenance: {{ license: '', notes: '' }} }});
const json = async (path) => {{
  if (path === '/presets') return [{{ preset: current(), exported: true, previewed }}];
  if (path === '/build') {{ previewed = true; return {{ key: 'k', seconds: 1, manifest: manifest('new') }}; }}
  return manifest(path.endsWith('from=export') ? 'old' : 'new');
}};
{functions}
(async () => {{
  await loadStarts();
  await showFace('ann');
  const ok = await runBuild();
  console.log(JSON.stringify({{ ok, loaded }}));
}})();
"""
    run = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(run.stdout) == {"ok": True, "loaded": ["ann?from=export&v=old", "ann?from=preview&v=new"]}


# ---- starting it --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "with_token", "warns"),
    [("127.0.0.1", False, False), ("::1", False, False), ("0.0.0.0", False, True), ("0.0.0.0", True, False)],
)
def test_an_editor_on_the_network_without_a_token_says_so(
    tmp_path, monkeypatch, host: str, with_token: bool, warns: bool
) -> None:
    monkeypatch.setattr("uvicorn.run", lambda *args, **kwargs: None)
    if with_token:
        monkeypatch.setenv("ARGUS_MASK_EDITOR_TOKEN", TOKEN)
    result = CliRunner().invoke(cli, ["editor", "--host", host, "--assets-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert ("refuses every change until ARGUS_MASK_EDITOR_TOKEN" in " ".join(result.output.split())) is warns
