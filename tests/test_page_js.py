"""The editor pages' JavaScript, run in node where it can be held without a browser.

Each test takes the functions it needs out of the page's source and runs them against a small fake DOM and
promises the test resolves in the order it wants: the races are in which reply comes back first.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_viewer_js import _block

PAGE = Path(__file__).resolve().parent.parent / "src" / "argus_mask" / "editor" / "page"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

# A fake DOM: enough of an element for el(), replaceChildren, listeners and focus.
DOM = r"""
class Node {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.dataset = {}; this.listeners = {};
    this.style = {}; this.hidden = false; this.value = ''; this.textContent = ''; this.title = '';
    // Properties a real element has: el() sets these, and anything else as an attribute.
    for (const k of ['className', 'type', 'placeholder', 'src', 'preload', 'href']) this[k] = '';
    for (const k of ['readOnly', 'disabled', 'checked', 'controls']) this[k] = false;
    this.classList = { toggle() {}, add() {}, remove() {} }; }
  append(...kids) { for (const k of kids) this.children.push(typeof k === 'string' ? { text: k } : k); }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  addEventListener(type, f) { (this.listeners[type] ||= []).push(f); }
  dispatch(type) { for (const f of this.listeners[type] || []) f({ target: this }); }
  setAttribute(k, v) { (this.attrs ||= {})[k] = String(v); }
  focus() { document.activeElement = this; }
  setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
  get options() { return this.all((c) => c.tagName === 'OPTION'); }   // optgroups' too, as a select's are
  all(pred, out = []) { for (const c of this.children) if (c instanceof Node) { if (pred(c)) out.push(c); c.all(pred, out); } return out; }
  querySelectorAll(sel) { return this.all((n) => n.tagName === sel.toUpperCase()); }
}
const ids = {};
const document = {
  activeElement: null,
  createElement: (tag) => new Node(tag),
  getElementById: (id) => (ids[id] ||= new Node('div')),
  querySelector: () => new Node('div'),
  querySelectorAll: () => [],
};
const requestAnimationFrame = () => 0;
const revoked = [];
let blobs = 0;
URL.createObjectURL = () => `blob:${++blobs}`;
URL.revokeObjectURL = (u) => revoked.push(u);
// A promise the test settles by hand, to have replies arrive in any order.
function later() { let resolve; const p = new Promise((r) => { resolve = r; }); p.resolve = resolve; return p; }
const tick = () => new Promise((r) => setTimeout(r, 0));
"""


def _function(source: str, head: str) -> str:
    """The function that starts with ``head``, to its closing brace (its parameters may hold braces)."""
    start = source.index(head)
    body = source.index(") {", start) + 2
    return source[start:body] + _block(source, body)


def _page_dom() -> str:
    """reach.js's ``$`` and ``el``, as the pages import them."""
    reach = (PAGE / "reach.js").read_text(encoding="utf-8").replace("export ", "")
    return reach[reach.index("const $ = ") : reach.index("function status(")]


def _helpers(source: str, end: str) -> str:
    """The page's opening helpers ($, el, store, json): reach.js plus the page up to ``end``."""
    start = source.index("const store") if "const store" in source[: source.index(end)] else 0
    return _page_dom() + source[start : source.index(end)]


# The pages' shared fetch helpers (reach.js) as the page modules import them, but json: each test stubs its own.
_REACH_JS = (
    (PAGE / "reach.js")
    .read_text(encoding="utf-8")
    .replace("import { EDITOR } from './config.js';", "const EDITOR = '';")
    .replace("export ", "")
)
REACH = _REACH_JS[: _REACH_JS.index("// GET or send JSON")]


def _node(script: str) -> object:
    run = subprocess.run(
        ["node", "--input-type=module", "-e", DOM + REACH + script],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_a_build_asked_for_during_an_export_runs_when_it_ends() -> None:
    """The export holds ``busy``: a build queued in that time (``again``) is scheduled once the export finishes."""
    source = (PAGE / "editor.js").read_text(encoding="utf-8")
    at = source.index("$('export').addEventListener('click', async () =>")
    handler = source[at:].split("async () =>", 1)[1]
    handler = "async () =>" + _block(handler, 0)
    out = _node(f"""
let shown = {{ id: 'f1', name: 'F' }};
const made = new Map();
const window = {{ confirm: () => true }};
let busy = false; let again = false; let submitted = false;
const scheduled = [];
const schedule = (d) => scheduled.push(d); const runBuild = () => {{}};
const meta = () => {{}}; const status = () => {{}}; const openScreen = () => {{}}; const loadStarts = async () => {{}};
const reply = later();
const json = () => reply;
const exportClick = {handler};
const done = exportClick();
await tick();
again = true;   // a submit or the live timer, seeing busy
reply.resolve({{ path: 'assets/f1' }});
await done;
console.log(JSON.stringify({{ busy, again, scheduled }}));
""")
    assert out == {"busy": False, "again": False, "scheduled": [0]}


VOICES = (PAGE / "voices.js").read_text(encoding="utf-8")
VOICES_HELPERS = (
    _helpers(VOICES, "\n// Scripts for generated")
    + "\nconst verdictClass = (v) => v;\nconst checksTable = () => el('table');\n"
)


def test_a_missing_clip_is_not_posted_as_audio() -> None:
    """Re-checking a clip that is gone (404) says it could not be read, and does not send the error page on."""
    out = _node(f"""
const $ = (id) => document.getElementById(id);
let setReport = null;
const clips = [];
const paintClips = () => {{}}; const paintMake = () => {{}}; const assessSet = () => {{}};
let posted = 0;
const json = async () => {{ posted += 1; return {{ sha: 'abc', report: {{}} }}; }};
globalThis.fetch = async () => ({{ ok: false, status: 404, blob: async () => '<html>missing</html>' }});
{_function(VOICES, "async function check(")}
const clip = {{ name: 'a.wav', transcript: 'Hello.', sha: 'dead', url: '/voice/clip/dead' }};
await check(clip);
console.log(JSON.stringify({{ error: clip.error, posted, checking: clip.checking }}));
""")
    assert out["posted"] == 0 and out["checking"] is False
    assert "could not be read" in out["error"]


def test_make_stays_disabled_when_voices_cannot_be_made_and_no_reason_is_given() -> None:
    out = _node(f"""
const $ = (id) => document.getElementById(id);
let state = {{ can_make: false }};
let setReport = null;
const clips = [];
{_function(VOICES, "function paintMake(")}
paintMake();
const blocked = {{ disabled: $('v-make').disabled, note: $('v-note').textContent }};
state = {{ can_make: false, reason: 'The TTS service is down.' }};
paintMake();
console.log(JSON.stringify({{ blocked, reason: $('v-note').textContent, disabled: $('v-make').disabled }}));
""")
    assert out["blocked"] == {"disabled": True, "note": "Voices cannot be made right now."}
    assert out["disabled"] is True and out["reason"] == "The TTS service is down."


def test_only_the_latest_set_verdict_gates_make() -> None:
    """Two assessments in flight: the one for the set chosen last stands, however the replies arrive."""
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const verdictClass = (v) => v; const checksTable = () => el('table');
let setReport = null; let assessSeq = 0;
const clips = [{{ use: true, report: {{ id: 1 }} }}, {{ use: true, report: {{ id: 2 }} }}];
const replies = [];
const post = () => {{ const p = later(); replies.push(p); return p; }};
const gated = [];
const paintMake = () => gated.push(setReport?.verdict);
{_function(VOICES, "async function assessSet(")}
const first = assessSet();
clips[1].use = false;   // the user drops a clip: a second assessment, for one clip
const second = assessSet();
replies[1].resolve({{ verdict: 'not suitable', metrics: {{ speech_seconds: 4 }}, checks: [] }});
await second;
replies[0].resolve({{ verdict: 'good', metrics: {{ speech_seconds: 30 }}, checks: [] }});
await first;
console.log(JSON.stringify({{ verdict: setReport.verdict, gated }}));
""")
    # Each assessment clears the verdict before it asks (null gates Make), and only the latest one's stands.
    assert out == {"verdict": "not suitable", "gated": [None, None, "not suitable"]}


def test_trying_a_voice_shows_a_structured_refusal_as_text_and_frees_the_last_sample() -> None:
    """A validation error's detail is a list: it reads as its fields and messages (reach.js's detailOf, as on every
    page), not ``[object Object]``. Each new sample frees the last."""
    out = _node(f"""
{VOICES_HELPERS}
globalThis.localStorage = {{ getItem: () => null, setItem: () => {{}} }};
const answers = [
  {{ ok: false, statusText: 'Unprocessable', json: async () => ({{ detail: [{{ loc: ['body', 'text'], msg: 'too long' }}] }}) }},
  {{ ok: true, blob: async () => 'a' }},
  {{ ok: true, blob: async () => 'b' }},
];
globalThis.fetch = async () => answers.shift();
const audio = $('try-audio'); audio.src = ''; audio.play = async () => {{}};
{_function(VOICES, "async function tryVoice(")}
await tryVoice();
const refused = $('try-note').textContent;
await tryVoice(); await tryVoice();
console.log(JSON.stringify({{ refused, src: audio.src, revoked }}));
""")
    assert out["refused"] == "text: too long"
    assert out["src"] == "blob:2"
    assert out["revoked"] == ["blob:1"]


# What holds a repaint back while the page is pressed: from its state to the function that reads it.
_, _found, _rest = VOICES.partition("let pressed = false;")
PRESS = _found + _rest.partition("function paintClips(")[0]
CLIPS = f"""
{VOICES_HELPERS}
let setReport = null;
const clips = [
  {{ key: 'a', name: 'a.wav', transcript: 'One.', use: true, url: 'blob:a', report: null }},
  {{ key: 'b', name: 'b.wav', transcript: '', use: true, url: 'blob:b', report: null }},
];
const assessSet = () => {{}}; let check = () => {{}}; const paintMake = () => {{}}; const drawWave = () => {{}};
{PRESS}
{_function(VOICES, "function paintClips(")}
const areas = () => $('clips').querySelectorAll('textarea');
"""


def test_a_repaint_keeps_a_transcript_being_typed() -> None:
    """Another clip's check ending repaints every card: the text typed but not yet committed stays, with the focus."""
    out = _node(f"""
{CLIPS}
paintClips();
const typing = areas()[1];
typing.value = 'Hello the';
typing.dispatch('input');
typing.focus(); typing.setSelectionRange(5, 9);
paintClips();   // a background check ends
const now = areas()[1];
console.log(JSON.stringify({{ value: now.value, focused: document.activeElement === now, at: [now.selectionStart, now.selectionEnd],
  committed: clips[1].transcript }}));
""")
    assert out == {"value": "Hello the", "focused": True, "at": [5, 9], "committed": ""}


def test_removing_a_clip_frees_its_audio() -> None:
    out = _node(f"""
{CLIPS}
paintClips();
$('clips').all((n) => n.textContent === 'Remove')[0].onclick();
console.log(JSON.stringify({{ revoked, left: clips.map((c) => c.key) }}));
""")
    assert out == {"revoked": ["blob:a"], "left": ["b"]}


def test_a_late_voice_list_for_an_old_tts_is_dropped() -> None:
    """The TTS URL changes A then B: A's list arriving last does not fill the select for B."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const store = {{ get: (k, f) => f, set() {{}} }};
let state = {{ tts_voice: '' }};
const updateCli = () => {{}};
const replies = {{}};
const json = (url) => (replies[url] = later());
let voicesFor = null; let face = '';
let configured = null; let typedService = null; let services = [];
const OTHER = '\\u0001other'; const AT = '\\u0002'; const VOICES_RETRY_MS = 15000; let voicesRetry = null;
const faceVoice = () => null;
{_function(source, "function wantedVoice(")}
{_function(source, "function selectVoice(")}
{_function(source, "function followVoice(")}
{_function(source, "function fillVoices(")}
{_function(source, "async function loadVoices(")}
const splitValue = (v) => (v.includes(AT) ? [v.slice(0, v.indexOf(AT)), v.slice(v.indexOf(AT) + 1)] : ['', v]);
const host = (url) => url;
$('tts').value = 'http://a'; const a = loadVoices();
$('tts').value = 'http://b'; const b = loadVoices();
replies['/voices/all'].resolve({{ services: [] }});
await new Promise((r) => setTimeout(r, 0));
replies['/voices?tts=' + encodeURIComponent('http://b')].resolve({{ listed: true, voices: [{{ name: 'from-b' }}] }}); await b;
replies['/voices?tts=' + encodeURIComponent('http://a')].resolve({{ listed: true, voices: [{{ name: 'from-a' }}] }}); await a;
console.log(JSON.stringify($('voice').options.map((o) => o.value)));
""")
    assert out == ["", "http://b\u0002from-b", "\u0001other"]


def test_a_service_with_no_voices_yet_is_asked_again_and_keeps_the_pick() -> None:
    """XTTS lists none while its model loads: the page asks again later, keeping what was picked meanwhile."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const store = {{ get: (k, f) => f, set() {{}} }};
let state = {{ tts_voice: '' }};
const updateCli = () => {{}};
const miso = {{ tts_url: 'http://miso', default: true, voices: [{{ name: '1' }}] }};
const cold = {{ tts_url: 'http://xtts', voices: [], reason: 'no voices listed yet' }};
const warm = {{ tts_url: 'http://xtts', voices: [{{ name: 'speaker:Rosemary Okafor' }}] }};
const answers = [{{ services: [miso, cold] }}, {{ services: [miso, warm] }}];
let asked = 0;
const json = async () => answers[asked++];
const timers = []; globalThis.setTimeout = (fn) => timers.push(fn) ; globalThis.clearTimeout = () => {{}};
let voicesFor = null; let face = '';
let configured = null; let typedService = null; let services = [];
const OTHER = '\\u0001other'; const AT = '\\u0002'; const VOICES_RETRY_MS = 0; let voicesRetry = null;
const faceVoice = () => null;
{_function(source, "function wantedVoice(")}
{_function(source, "function selectVoice(")}
{_function(source, "function followVoice(")}
{_function(source, "function fillVoices(")}
{_function(source, "async function loadVoices(")}
const splitValue = (v) => (v.includes(AT) ? [v.slice(0, v.indexOf(AT)), v.slice(v.indexOf(AT) + 1)] : ['', v]);
const host = (url) => url;
$('tts').value = 'http://miso'; await loadVoices();
const waiting = $('voice').options.filter((o) => o.disabled).map((o) => o.textContent);
$('voice').value = 'http://miso' + AT + '1';   // picked while XTTS was still loading
timers.shift()(); await new Promise((r) => setImmediate(r));
console.log(JSON.stringify({{ asked, waiting, retries: timers.length, picked: $('voice').value,
  listed: $('voice').options.map((o) => o.value).includes('http://xtts' + AT + 'speaker:Rosemary Okafor') }}));
""")
    assert out == {
        "asked": 2,
        "waiting": ["no voices listed yet"],
        "retries": 0,  # every service has voices now: no more asking
        "picked": "http://miso\u00021",
        "listed": True,
    }


def test_superseded_voice_retry_reschedules_and_follow_voice_does_not_skip_load() -> None:
    """A superseded retry with a cold service must reschedule, and followVoice must not block loadVoices."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const store = {{ get: (k, f) => f, set() {{}} }};
let state = {{ tts_voice: '' }};
const updateCli = () => {{}};
const timers = [];
globalThis.setTimeout = (fn) => {{ timers.push(fn); return timers.length; }};
globalThis.clearTimeout = () => {{}};
let voicesFor = null; let face = '';
let configured = null; let typedService = null; let services = [];
const OTHER = '\\u0001other'; const AT = '\\u0002'; const VOICES_RETRY_MS = 15000; let voicesRetry = null;
const faceVoice = () => null;
const cold = {{ tts_url: 'http://xtts', voices: [], reason: 'loading' }};
const asked = [];
let pendingAll = null;
const json = (url) => {{
  asked.push(url);
  if (url === '/voices/all') return (pendingAll = later());
  return Promise.resolve({{ listed: true, voices: [{{ name: 'typed-v' }}] }});
}};
{_function(source, "function wantedVoice(")}
{_function(source, "function selectVoice(")}
{_function(source, "function followVoice(")}
{_function(source, "function fillVoices(")}
{_function(source, "async function loadVoices(")}
const splitValue = (v) => (v.includes(AT) ? [v.slice(0, v.indexOf(AT)), v.slice(v.indexOf(AT) + 1)] : ['', v]);
const host = (url) => url;

// 1. Superseded retry with a cold service still reschedules voicesRetry.
$('tts').value = 'http://xtts';
const first = loadVoices(true);
voicesFor = 'http://other';
pendingAll.resolve({{ services: [cold] }});
await first;
const retryScheduled = timers.length === 1;

// 2. followVoice updates $('tts').value without setting voicesFor, so a subsequent loadVoices() loads it.
asked.length = 0;
voicesFor = 'http://a';
configured = Promise.resolve([{{ tts_url: 'http://a', voices: [{{ name: 'v1' }}] }}]);
$('tts').value = 'http://a';
$('voice').replaceChildren(el('option', {{ value: 'http://typed' + AT + 'v2' }}));
$('voice').value = 'http://typed' + AT + 'v2';
followVoice();
await loadVoices();
const loadedTyped = asked.includes('/voices?tts=' + encodeURIComponent('http://typed'));
console.log(JSON.stringify({{ retryScheduled, loadedTyped }}));
""")
    assert out == {"retryScheduled": True, "loadedTyped": True}


def test_overlapping_reviews_show_one_face_throughout() -> None:
    """Face X's model loading after face Y's: the side panel and buttons are Y's, as the stage is."""
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const enc = encodeURIComponent; const main = () => 'export'; const status = () => {{}}; const restSets = () => {{}};
const modelUrl = (id) => id;
const face = (id) => ({{ id, name: id.toUpperCase(), model: {{ sha256: id, file: 'f.glb', format: 'gltf' }}, framing: {{}}, blendshapes: [],
  provenance: {{ license: 'CC0', kind: 'synthetic', cleared: true, source: 's', notes: '' }} }});
const json = async (url) => (url.startsWith('/face/') ? face(url.split('/')[2].split('?')[0]) : url === '/scenes' ? [] : {{}});
const loads = []; const posed = []; const scenes = [];
const stage = {{
  attach() {{}},
  load: (url) => {{ const p = later(); loads.push(p); return p; }},
  poseButtons: (box, _, o) => posed.push(o.faceId),
  setScene: async (n) => scenes.push(n),
  setShot: () => {{}},
}};
let reviewClicks = 0; let reviewSeq = 0;
{_function(source, "async function openReview(")}
{_function(source, "async function backdropPicker(")}
const x = openReview({{ id: 'x' }}); await tick();
const y = openReview({{ id: 'y' }}); await tick();
loads[1].resolve(); await y;
loads[0].resolve(); await x;
console.log(JSON.stringify({{ name: $('m-name').textContent, posed, scenes: scenes.length }}));
""")
    assert out == {"name": "Y (y)", "posed": ["y"], "scenes": 1}


def _reviews(source: str, script: str, extra: str = "{}") -> object:
    """openReview and its backdrop picker over a stage whose loads the test settles; ``face(id)`` is a manifest.

    ``posed`` is every face pose buttons were made for, in order (a history, not what is on screen); the buttons
    themselves go into ``m-poses``. *extra* is a JS object of more to report."""
    counters = source[source.index("let reviewClicks = 0;") : source.index("async function openReview(")]
    return _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const enc = encodeURIComponent; const main = () => 'export'; const restSets = () => {{}};
const said = []; const status = (text) => said.push(text);
const modelUrl = (id) => id;
const face = (id) => ({{ id, name: id.toUpperCase(), model: {{ sha256: id, file: 'f.glb', format: 'gltf' }}, framing: {{}}, blendshapes: [],
  provenance: {{ license: 'CC0', kind: 'synthetic', cleared: true, source: 's', notes: '' }} }});
const manifests = {{}};   // a face id here: its manifest waits for the test to settle it
const json = async (url) => {{
  if (!url.startsWith('/face/')) return url === '/scenes' ? [] : {{}};
  const id = url.split('/')[2].split('?')[0];
  return id in manifests ? manifests[id] : face(id);
}};
const loads = []; const posed = [];
const stage = {{
  attach() {{}},
  load: (url) => {{ const p = later(); p.url = url; loads.push(p); return p; }},
  poseButtons: (box, _, o) => {{ posed.push(o.faceId); box.append(el('button', {{ textContent: o.faceId }})); }},
  setScene: async () => {{}},
  setShot: () => {{}},
}};
const shown = () => ({{ name: $('m-name').textContent, posed, loads: loads.map((l) => l.url), side: $('m-side').children.length > 0, said }});
{counters}
{_function(source, "async function openReview(")}
{_function(source, "async function backdropPicker(")}
{script}
console.log(JSON.stringify({{ ...shown(), ...({extra}) }}));
""")


def test_a_review_that_cannot_load_leaves_the_one_in_progress_whole() -> None:
    """X's model still loading when a click on Y is refused (it has no manifest): X finishes as it would have.

    The stage is X's either way: Y never reached it. So the name, the pose buttons and the side panel (whose
    pickers save a rest set and a backdrop) must be X's too, not those of the review before.
    """
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _reviews(
        source,
        """
manifests.y = Promise.reject(new Error('no manifest.json')); manifests.y.catch(() => {});
const x = openReview({ id: 'x' }); await tick();
await openReview({ id: 'y' });
loads[0].resolve(); await x;
""",
    )
    assert out == {"name": "X (x)", "posed": ["x"], "loads": ["x"], "side": True, "said": ["no manifest.json"]}


def test_a_manifest_arriving_late_for_an_earlier_click_never_takes_the_stage() -> None:
    """X clicked, then Y: Y's manifest comes first and Y has the stage; X's, arriving after, loads nothing."""
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _reviews(
        source,
        """
manifests.x = later();
const x = openReview({ id: 'x' }); await tick();
const y = openReview({ id: 'y' }); await tick();
manifests.x.resolve(face('x')); await x;
loads[0].resolve(); await y;
""",
    )
    assert out == {"name": "Y (y)", "posed": ["y"], "loads": ["y"], "side": True, "said": []}


def test_an_open_pack_with_few_assets_can_be_closed() -> None:
    """A pack of three assets opened with no filter keeps its ``Hide assets`` button."""
    source = (PAGE / "packs.js").read_text(encoding="utf-8")
    out = _node(f"""
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props);
  n.append(...children.filter((c) => c !== null && c !== undefined && c !== false)); return n; }};
const SHOWN = 12; const USED = new Set(['hair']); const open = new Set();
const licenceClass = () => 'good'; const assetCard = () => el('div'); const action = () => el('span'); const render = () => {{}};
const location = {{ href: 'http://203.0.113.10:8110/packs.html' }};
{_function(source, "function webPage(")}
{_function(source, "function packCard(")}
const pack = {{ id: 'p', page: '#', license: 'CC0', assets: [1, 2, 3].map((i) => ({{ type: 'hair', name: `a${{i}}` }})) }};
const button = (card) => card.all((n) => n.tagName === 'BUTTON').map((b) => b.textContent);
const closed = button(packCard(pack, pack.assets, false));
open.add('p');
const opened = button(packCard(pack, pack.assets, false));
console.log(JSON.stringify({{ closed, opened }}));
""")
    assert out == {"closed": ["Show 3 assets"], "opened": ["Hide assets"]}


def test_a_qr_code_drawn_on_a_canvas_is_not_transposed() -> None:
    """``renderTo2dContext`` puts module (row, col) at x = col, y = row, as the image and table renderers do."""
    script = f"""
const qrcode = require({json.dumps(str(PAGE / "qr" / "qrcode.js"))});
const qr = qrcode(0, 'M');
qr.addData('http://203.0.113.10:8109/?face=stock-01&kiosk=1');
qr.make();
const dark = new Set();
const ctx = {{ fillStyle: '', fillRect(x, y) {{ if (this.fillStyle === 'black') dark.add(`${{x}},${{y}}`); }} }};
qr.renderTo2dContext(ctx, 1);
const n = qr.getModuleCount();
let wrong = 0, asymmetric = 0;
for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) {{
  if (qr.isDark(r, c) !== dark.has(`${{c}},${{r}}`)) wrong++;
  if (qr.isDark(r, c) !== qr.isDark(c, r)) asymmetric++;
}}
console.log(JSON.stringify({{ wrong, asymmetric: asymmetric > 0 }}));
"""
    run = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(run.stdout) == {"wrong": 0, "asymmetric": True}


EL = (
    "const el = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props);\n"
    "  n.append(...children.filter((c) => c !== null && c !== undefined && c !== false)); return n; };\n"
    "const $ = (id) => document.getElementById(id);\n"
)
_THUMBS_JS = (PAGE / "thumbs.js").read_text(encoding="utf-8")
THUMBS = f"""
const WIDTH = 480, HEIGHT = 576; let queue = Promise.resolve(); let stage = null;
const snaps = [], sent = [];
class Stage {{ async load() {{}} async snapshot() {{ snaps.push(1); return `still:${{snaps.length}}`; }} }}
const modelUrl = (id) => id;
{_function(_THUMBS_JS, "function still(").replace("function", "async function", 1)}
{_function(_THUMBS_JS, "function render(").replace("function", "async function", 1)}
"""


def test_a_stored_picture_is_shown_without_rendering() -> None:
    out = _node(f"""
{THUMBS}
globalThis.fetch = async () => ({{ ok: true, blob: async () => new Blob(['jpeg']) }});
const url = await still('f1');
console.log(JSON.stringify({{ blob: url.startsWith('blob:'), rendered: snaps.length }}));
""")
    assert out == {"blob": True, "rendered": 0}


def test_a_missing_picture_is_rendered_and_sent_to_be_kept() -> None:
    out = _node(f"""
{THUMBS}
globalThis.fetch = async (url, options) => {{
  if (options?.method === 'PUT') sent.push(url);
  if (url.startsWith('/thumb/')) return {{ ok: false }};
  return {{ ok: true, json: async () => ({{ model: {{ sha256: 'aa' }} }}), blob: async () => new Blob(['jpeg']) }};
}};
const url = await still('f1');
console.log(JSON.stringify({{ url, sent }}));
""")
    assert out == {"url": "still:1", "sent": ["/thumb/f1?from=export&model=aa"]}


def test_a_still_of_a_face_with_no_model_says_so() -> None:
    """An ok reply that is not a manifest (no ``model``) rejects with the reason, not a TypeError."""
    out = _node(f"""
{THUMBS}
globalThis.fetch = async (url) => ({{ ok: !url.startsWith('/thumb/'), json: async () => ({{}}) }});
const why = await still('f1').then(() => 'loaded', (err) => `${{err.constructor.name}}: ${{err.message}}`);
console.log(JSON.stringify(why));
""")
    assert out == "Error: f1 has no model"


def test_a_still_whose_manifest_is_not_json_says_the_face_has_no_model() -> None:
    """A body that is not JSON is read as {}: the same 'has no model' refusal, not a SyntaxError."""
    out = _node(f"""
{THUMBS}
globalThis.fetch = async (url) => ({{ ok: !url.startsWith('/thumb/'), json: async () => {{ throw new SyntaxError('not JSON'); }} }});
const why = await still('f1').then(() => 'loaded', (err) => `${{err.constructor.name}}: ${{err.message}}`);
console.log(JSON.stringify(why));
""")
    assert out == "Error: f1 has no model"


def test_a_failed_alias_reload_is_reported_not_unhandled() -> None:
    """setAlias's catch reloads the list: if that reload fails too, both errors are shown and setAlias returns false."""
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _node(f"""
{EL}
const said = [];
const status = (text, bad) => said.push([text, Boolean(bad)]);
const enc = encodeURIComponent;
const json = async () => {{ throw new Error('alias refused'); }};
const load = async () => {{ throw new Error('saved unreachable'); }};
{_function(source, "async function setAlias(")}
const ok = await setAlias('holly', 'f1');
console.log(JSON.stringify({{ ok, said }}));
""")
    assert out == {"ok": False, "said": [["alias refused (and the list did not reload: saved unreachable)", True]]}


def test_a_refused_alias_still_says_why_after_the_list_reloads() -> None:
    """load() ends with how many faces there are: the refusal must be what is left on the page, marked as an error."""
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _node(f"""
{EL}
const said = [];
const status = (text, bad) => said.push([text, Boolean(bad)]);
const enc = encodeURIComponent;
let rows = []; let aliases = {{}};
const render = () => {{}}; const renderAliases = () => {{}}; const watchScreens = () => {{}};
const json = async (url, opts) => {{
  if (opts?.method === 'PUT') throw new Error('alias refused');
  return url === '/aliases' ? {{ aliases: {{}} }} : [{{ id: 'f1' }}];
}};
{_function(source, "async function setAlias(")}
{_function(source, "async function load(")}
const ok = await setAlias('holly', 'f1');
console.log(JSON.stringify({{ ok, last: said.at(-1), reloaded: said.some(([text]) => text === '1 face.') }}));
""")
    assert out == {"ok": False, "last": ["alias refused", True], "reloaded": True}


def test_a_pack_page_that_is_not_a_web_page_is_not_a_link() -> None:
    """A catalogue's ``javascript:`` or ``data:`` page is shown as text: only http and https become a link."""
    source = (PAGE / "packs.js").read_text(encoding="utf-8")
    out = _node(f"""
{EL}
const location = {{ href: 'http://203.0.113.10:8110/packs.html' }};
const SHOWN = 12; const USED = new Set(['hair']); const open = new Set();
const licenceClass = () => 'good'; const assetCard = () => el('div'); const action = () => el('span'); const render = () => {{}};
{_function(source, "function webPage(")}
{_function(source, "function packCard(")}
const links = (page) => packCard({{ id: 'p', page, license: 'CC0', assets: [] }}, [], false).all((n) => n.tagName === 'A').map((a) => a.href);
const pages = ['javascript:alert(1)', 'data:text/html,x', 'https://example.org/p', null, undefined, '', 'p.html'];
console.log(JSON.stringify(pages.map(links)));
""")
    # No page, or a relative one, is text too: not a link to the editor's own /null or /p.html.
    assert out == [[], [], ["https://example.org/p"], [], [], [], []]


def test_pack_thumbnail_that_is_not_a_web_page_is_not_an_img() -> None:
    """Only absolute http/https thumbnail URLs produce an <img>; relative or non-http(s) URLs render as noimg."""
    source = (PAGE / "packs.js").read_text(encoding="utf-8")
    out = _node(f"""
{EL}
const USED = new Set(['hair']);
{_function(source, "function webPage(")}
{_function(source, "function assetCard(")}
const imgs = (thumb) => assetCard({{ name: 'a', type: 'hair', author: 'x', license: 'CC0', thumb }}).all((n) => n.tagName === 'IMG').map((i) => i.src);
const thumbs = ['javascript:alert(1)', 'data:image/png;base64,AA', '/local.png', 'thumb.png', 'https://example.org/t.png', null, ''];
console.log(JSON.stringify(thumbs.map(imgs)));
""")
    assert out == [[], [], [], [], ["https://example.org/t.png"], [], []]


def test_pack_install_poll_updates_actions_in_place_without_full_rerender() -> None:
    """Polling an in-progress pack install must update the pack's action in place instead of calling render()."""
    source = (PAGE / "packs.js").read_text(encoding="utf-8")
    helper = _function(source, "function updateActions(") if "function updateActions(" in source else ""
    out = _node(f"""
{EL}
let renders = 0;
const render = () => {{ renders += 1; }};
const mb = (b) => `${{b}}B`;
const jobs = new Map();
const data = {{
  ready: true,
  packs: [
    {{ id: 'p1', installed: false, installable: true, bytes: 100 }},
    {{ id: 'p2', installed: false, installable: true, bytes: 200 }},
  ],
}};
const actNode = (cls, btn) => ({{
  className: cls,
  replaced: [],
  replaceWith(next) {{ this.replaced.push(next); }},
  querySelector(sel) {{ return sel === '.act' ? this : sel === '.act button' ? btn : null; }},
}});
const p1Act = actNode('act', null);
const p2Btn = {{ disabled: true, title: '' }};
const p2Act = actNode('act', p2Btn);
ids['pack-p1'] = p1Act;
ids['pack-p2'] = p2Act;
globalThis.setTimeout = (fn) => {{ fn(); return 0; }};
const replies = [
  {{ id: 'j1', pack: 'p1', state: 'downloading', done_bytes: 50, total_bytes: 100 }},
  {{ id: 'j1', pack: 'p1', state: 'failed', error: 'network' }},
];
const json = async () => replies.shift();
{_function(source, "function action(")}
{helper}
{_function(source, "async function follow(")}
await follow({{ id: 'j1', pack: 'p1', state: 'downloading', done_bytes: 0, total_bytes: 100 }});
console.log(JSON.stringify({{ renders, updates: p1Act.replaced.length, p2Disabled: p2Btn.disabled }}));
""")
    assert out == {"renders": 0, "updates": 2, "p2Disabled": False}


def test_only_the_latest_check_of_a_clip_stands() -> None:
    """Two quick transcript edits: the older check's reply never overwrites the newer, nor ungates Make early."""
    out = _node(f"""
let paints = 0;
const paintClips = () => {{}}; const paintMake = () => {{}}; const assessSet = () => {{}};
const replies = [];
const json = () => {{ const p = later(); replies.push(p); return p; }};
{_function(VOICES, "async function check(")}
const clip = {{ name: 'a.wav', transcript: 'old', url: 'blob:a' }};
const first = check(clip, 'wav'); await tick();
clip.transcript = 'new';
const second = check(clip, 'wav'); await tick();
replies[0].resolve({{ sha: 's', report: {{ transcript: 'old' }} }}); await first;
const checkingAfterOld = clip.checking;
replies[1].resolve({{ sha: 's', report: {{ transcript: 'new' }} }}); await second;
// and the other way round: the newer reply first, the older last
const third = check(clip, 'wav'); await tick();
const fourth = check(clip, 'wav'); await tick();
replies[3].resolve({{ sha: 's', report: {{ transcript: 'fourth' }} }}); await fourth;
replies[2].resolve({{ sha: 's', report: {{ transcript: 'third' }} }}); await third;
console.log(JSON.stringify({{ checkingAfterOld, report: clip.report.transcript, checking: clip.checking }}));
""")
    assert out == {"checkingAfterOld": True, "report": "fourth", "checking": False}


def test_an_alias_to_a_face_not_served_shows_that_face() -> None:
    """An alias whose face is refused or gone: its select shows that face, not the first served one."""
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _node(f"""
{EL}
const rows = [{{ id: 'a', export: {{}} }}, {{ id: 'b', export: {{}} }}];
let aliases = {{ holly: 'gone' }};
const setAlias = () => {{}}; const openScreen = () => {{}}; const json = async () => {{}}; const load = async () => {{}};
const status = () => {{}}; const enc = encodeURIComponent; const window = {{ confirm: () => true }};
{_function(source, "function renderAliases(")}
renderAliases();
const pick = $('alias-list').all((n) => n.tagName === 'SELECT')[0];
console.log(JSON.stringify(pick.options.filter((o) => o.selected).map((o) => [o.value, Boolean(o.disabled)])));
""")
    assert out == [["gone", True]]


def test_refused_new_alias_keeps_chosen_face_in_picker() -> None:
    """When setAlias is refused and reloads, renderAliases keeps the face the user picked in #alias-face."""
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _node(f"""
{EL}
let rows = [{{ id: 'a', export: {{}} }}, {{ id: 'b', export: {{}} }}];
let aliases = {{}};
const openScreen = () => {{}}; const render = () => {{}}; const watchScreens = () => {{}};
const status = () => {{}}; const enc = encodeURIComponent; const window = {{ confirm: () => true }};
const json = async (url, opts) => {{
  if (opts?.method === 'PUT') throw new Error('bad alias name');
  if (url === '/saved') return rows;
  if (url === '/aliases') return {{ aliases }};
  return {{}};
}};
{_function(source, "function renderAliases(")}
{_function(source, "async function setAlias(")}
{_function(source, "async function load(")}
renderAliases();
$('alias-face').value = 'b';
const ok = await setAlias('bad name', 'b');
const selected = $('alias-face').options.filter((o) => o.selected).map((o) => o.value);
console.log(JSON.stringify({{ ok, selected }}));
""")
    assert out == {"ok": False, "selected": ["b"]}


def test_closing_a_review_still_loading_keeps_it_closed() -> None:
    """The manifest arriving after the modal was closed does not open it again, nor load the stage."""
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _node(f"""
{EL}
const window = {{ addEventListener() {{}} }};
const enc = encodeURIComponent; const main = () => 'export'; const status = () => {{}}; const modelUrl = (id) => id;
const reply = later();
const json = () => reply;
const loads = [];
const stage = {{ attach() {{}}, load: async (url) => loads.push(url), poseButtons() {{}}, setScene: async () => {{}} }};
let reviewClicks = 0; let reviewSeq = 0;
{_function(source, "async function openReview(")}
{_function(source, "function closeReview(")}
$('modal').hidden = true;
const review = openReview({{ id: 'x' }}); await tick();
closeReview();
reply.resolve({{ id: 'x', name: 'X', model: {{ sha256: 'x', format: 'gltf' }}, framing: {{}}, blendshapes: [], provenance: {{}} }});
await review;
console.log(JSON.stringify({{ hidden: $('modal').hidden, loads: loads.length }}));
""")
    assert out == {"hidden": True, "loads": 0}


def test_a_build_asked_for_during_an_export_runs_even_for_a_new_name() -> None:
    """Build pressed while an export runs, after only the name changed: it is built, not skipped as unchanged."""
    source = (PAGE / "editor.js").read_text(encoding="utf-8")
    at = source.index("$('export').addEventListener('click', async () =>")
    handler = "async () =>" + _block(source[at:].split("async () =>", 1)[1], 0)
    # The page's own Build (the form's submit), pressed while the export holds busy: not a flag set by hand.
    at = source.index("$('form').addEventListener('submit', (event) =>")
    submit = "(event) =>" + _block(source[at:].split("(event) =>", 1)[1], 0)
    out = _node(f"""
let shown = {{ id: 'f1', name: 'F' }};
const made = new Map();
const window = {{ confirm: () => true }};
let busy = false; let again = false; let submitted = false;   // editor.js's own flags, which both handlers share
const scheduled = []; const builds = []; const said = [];
const schedule = (d) => scheduled.push(d); const runBuild = () => builds.push(busy ? 'during the export' : 'build');
const meta = () => {{}}; const status = (text) => said.push(text); const openScreen = () => {{}};
const loadStarts = async () => {{}};
const reply = later();
const json = () => reply;
const exportClick = {handler};
const buildPressed = {submit};
const done = exportClick();
await tick();
let prevented = false;
buildPressed({{ preventDefault: () => {{ prevented = true; }} }});
const queued = {{ builds: [...builds], submitted, prevented }};
reply.resolve({{ path: 'assets/f1' }});
await done;
console.log(JSON.stringify({{ queued, busy, builds, scheduled, waited: said.some((t) => t.includes('this one follows')) }}));
""")
    assert out["queued"] == {"builds": [], "submitted": True, "prevented": True}  # held while the export runs
    assert out["waited"] is True
    assert {k: out[k] for k in ("busy", "builds", "scheduled")} == {"busy": False, "builds": ["build"], "scheduled": []}


EDITOR = (PAGE / "editor.js").read_text(encoding="utf-8")
_SUBMIT = EDITOR.index("$('form').addEventListener('submit', (event) =>")
EDITOR_BUILD = f"""
{EL}
let busy = false; let again = false; let submitted = false; let formGen = 0; let built = null; let shownContent = null;
let failedContent = null; let timer = null; let canBuild = true; let detached = false; let made = new Map();
const DEFAULT = {{ id: 'new', name: 'New', hair: 0 }}; let preset = {{ ...DEFAULT }};
const contentOf = (body) => JSON.stringify({{ ...body, id: undefined, name: undefined }});
let form = {{ id: 'a', name: 'A', hair: 1 }};
const current = () => ({{ ...form }});
const adopt = (p) => {{ form = {{ ...p }}; }}; const syncForm = () => {{}};
const saved = {{ id: 'saved', name: 'Saved', hair: 2 }};
const builds = [];
const json = async (url, opts) => {{
  if (url === '/presets') return [{{ preset: saved, exported: true, previewed: true }}];
  const reply = later(); builds.push({{ body: JSON.parse(opts.body), reply }}); return reply;
}};
const building = () => {{}}; const meta = () => {{}}; const status = () => {{}}; const remember = () => {{}};
const showBefore = async () => {{}}; const renderHistory = () => {{}};
const store = {{ get: (k, f) => f, set() {{}} }}; const live = () => false; const schedule = () => {{}};
const onShow = []; const showFace = async (id) => {{ onShow.push(id); }};
const built_ = (id) => ({{ manifest: {{ id }}, key: id, seconds: 1, cached: true }});
const settle = async () => {{ for (let i = 0; i < 20; i++) await tick(); }};
{_function(EDITOR, "async function loadStarts(")}
{_function(EDITOR, "async function runBuild(")}
const submit = {_block(EDITOR, EDITOR.index("(event) =>", _SUBMIT))};
const press = () => submit({{ preventDefault() {{}} }});
"""


def test_a_build_asked_for_during_a_build_runs_even_for_a_new_name() -> None:
    """Build pressed while Blender works, after only the name changed: the promised build runs when it ends."""
    out = _node(f"""
{EDITOR_BUILD}
press(); await tick();
form.name = 'B';   // meta() says: Name or id changed: Build to apply it
press(); await tick();
builds[0].reply.resolve(built_('a')); await settle();
console.log(JSON.stringify(builds.map((b) => b.body.name)));
""")
    assert out == ["A", "B"]


def test_a_face_chosen_during_a_build_keeps_the_stage() -> None:
    """A saved face picked while a build runs stays on show, in the form and the selector, when the build ends."""
    out = _node(f"""
{EDITOR_BUILD}
await loadStarts();
press(); await tick();
$('start').value = 'saved'; await $('start').onchange();
builds[0].reply.resolve(built_('a')); await settle();
console.log(JSON.stringify({{ onShow, start: $('start').value, form: form.id, shown: shownContent === contentOf(saved) }}));
""")
    assert out == {"onShow": ["saved"], "start": "saved", "form": "saved", "shown": True}


def test_a_build_finishing_after_a_saved_face_was_chosen_keeps_detached_for_undo() -> None:
    """When a build finishes after a saved face took the stage, detached stays true so Undo steps to that build."""
    out = _node(f"""
{EL}
let busy = false; let again = false; let submitted = false; let formGen = 0; let built = null; let shownContent = null;
let failedContent = null; let timer = null; let canBuild = true; let detached = false; let made = new Map();
let stepping = false; const HISTORY_MAX = 20;
const DEFAULT = {{ id: 'new', name: 'New', hair: 0 }}; let preset = {{ ...DEFAULT }};
const contentOf = (body) => JSON.stringify({{ ...body, id: undefined, name: undefined }});
let form = {{ id: 'a', name: 'A', hair: 1 }};
const current = () => ({{ ...form }});
const adopt = (p) => {{ form = {{ ...p }}; }}; const syncForm = () => {{}};
const saved = {{ id: 'saved', name: 'Saved', hair: 2 }};
const pending = [];
const json = async (url, opts) => {{
  if (url === '/presets') return [{{ preset: saved, exported: true, previewed: true }}];
  const reply = later(); pending.push({{ body: JSON.parse(opts.body), reply }}); return reply;
}};
let builds = [{{ preset: {{ id: 'prev', name: 'Prev', hair: 0 }}, key: 'prev' }}];
let at = 0;
const building = () => {{}}; const meta = () => {{}}; const status = () => {{}};
const showBefore = async () => {{}}; const renderHistory = () => {{}};
const store = {{ get: (k, f) => f, set() {{}} }}; const live = () => false; const schedule = () => {{}};
const showFace = async () => {{}};
const built_ = (id) => ({{ manifest: {{ id }}, key: id, seconds: 1, cached: true }});
const settle = async () => {{ for (let i = 0; i < 20; i++) await tick(); }};
{_function(EDITOR, "function remember(")}
{_function(EDITOR, "async function step(")}
{_function(EDITOR, "async function loadStarts(")}
{_function(EDITOR, "async function runBuild(")}
const submit = {_block(EDITOR, EDITOR.index("(event) =>", _SUBMIT))};
await loadStarts();
submit({{ preventDefault() {{}} }}); await tick();
$('start').value = 'saved'; await $('start').onchange();
pending[0].reply.resolve(built_('a')); await settle();
const afterFinish = {{ detached, at, count: builds.length }};
step(at - 1); await tick();
console.log(JSON.stringify({{ afterFinish, undoTarget: pending[1]?.body?.id ?? null }}));
""")
    assert out == {
        "afterFinish": {"detached": True, "at": 1, "count": 2},
        "undoTarget": "a",
    }


def test_a_demo_clip_that_fails_to_load_frees_its_audio_and_model() -> None:
    """A clip whose backdrop or files fail: its audio blob is revoked and its loaded model disposed."""
    source = (Path(__file__).resolve().parent.parent / "demo" / "player.js").read_text(encoding="utf-8")
    loader = source[source.index("async function load(") : source.index("function ready(")]
    out = _node(f"""
const statusEl = {{}}; const faces = new Map(); const audio = {{ src: '' }};
let files = 'ok';
const json = async (u) => {{
  if (files === 'broken') throw new Error('no clip.json');
  return u.endsWith('clip.json') ? {{ face: 'f', framing: 'head', scene: 'garden' }} : {{ id: 'f', model: {{ file: 'f.glb', format: 'gltf' }}, framing: {{}} }};
}};
const readTake = async () => ({{ frames: [], header: {{ blendshapes: [] }} }});
const audioUrl = async () => URL.createObjectURL();
const stale = () => false; const loadSplat = async () => {{}};
const disposed = []; const dispose = (root) => disposed.push(root.name);
const scene = {{ remove() {{}} }};
class GLTFLoader {{ async loadAsync() {{ return {{ scene: {{ name: 'model' }} }}; }} }}
const Backdrop = {{ create: async () => {{ throw new Error('no plate'); }} }};
const THREE = {{}}; const renderer = {{}}; const look = {{ summary: {{ quality: 'high' }} }};
{loader}
const errors = [];
await load('c1', 1).catch((e) => errors.push(e.message));
files = 'broken';
await load('c2', 2).catch((e) => errors.push(e.message));
await tick();
console.log(JSON.stringify({{ errors, revoked, disposed }}));
""")
    assert out == {"errors": ["no plate", "no clip.json"], "revoked": ["blob:1", "blob:2"], "disposed": ["model"]}


# ---- the guided builder (guided.js) -------------------------------------------------------------------

GUIDED = (PAGE / "guided.js").read_text(encoding="utf-8")
GUIDED_DOM = """
Object.assign(Node.prototype, { className: '', onclick: null, onsubmit: null, onchange: null, disabled: false, type: '',
  id: '', htmlFor: '', role: '' });
class Option extends Node { constructor(text, value) { super('option'); this.textContent = text; this.value = value; } }
// A select holds only a value one of its options has, as a real one does.
const plain = document.createElement;
document.createElement = (tag) => {
  const node = plain(tag);
  if (tag !== 'select') return node;
  let chosen = null;
  Object.defineProperty(node, 'value', {
    get() { return chosen === null ? (node.options[0]?.value ?? '') : chosen; },
    set(v) { chosen = node.options.some((o) => o.value === v) ? v : ''; },
  });
  node.remove = (i) => node.children.splice(i, 1);
  return node;
};
const status = () => {};
const enc = encodeURIComponent;
const badge = () => el('span');
let catalog = null; let buildId = 'guide'; const stages = new Map();
"""


def _guided(*names: str) -> str:
    """guided.js's el() and *names*, with the state they share."""
    el = _page_dom()
    state = "".join(
        line + "\n"
        for line in GUIDED.splitlines()
        if line.startswith(
            ("let record", "let activeCandidate", "const pending", "let previews", "let workspaceRender")
        )
    )
    functions = "\n".join(_function(GUIDED, f"function {n}(") for n in names)
    return GUIDED_DOM + el + state + functions


def test_previews_of_a_build_left_or_a_candidate_gone_are_let_go() -> None:
    """Each preview stage holds a head and a WebGL context (a page has about 16): opening another build lets the one
    before's go, and a reload lets go of a candidate the record no longer has, but not of one on its way."""
    out = _node(f"""
{_guided("dropStages", "keepRecorded")}
{_function(GUIDED, "async function openBuild(")}
const history = {{ replaceState() {{}} }};
const renderBuildList = () => {{}}; const renderWorkspace = () => {{}};
let answer = {{ candidates: {{ c1: {{}} }} }};
const json = async () => answer;
const disposed = [];
const stage = (key) => stages.set(key, {{ dispose: () => disposed.push(key) }});
for (const k of ['guide/c1', 'guide/c2', 'scene:guide/c1', 'other/c1', 'other/c2', 'scene:other/c1']) stage(k);
await openBuild('other');
const left = {{ disposed: disposed.splice(0), kept: [...stages.keys()] }};
answer = {{ candidates: {{ c2: {{}} }} }};
pending.add('c3');
stage('other/c3');
await openBuild('other');
console.log(JSON.stringify({{ left, gone: {{ disposed, kept: [...stages.keys()] }} }}));
""")
    assert out["left"] == {
        "disposed": ["guide/c1", "guide/c2", "scene:guide/c1", "other/c2"],
        "kept": ["other/c1", "scene:other/c1"],
    }
    assert out["gone"] == {"disposed": ["other/c1", "scene:other/c1"], "kept": ["other/c3"]}


def test_the_guided_pages_aria_reaches_the_dom() -> None:
    out = _node(f"""
{_guided()}
const tab = el('button', {{ type: 'button', className: 'on', 'aria-selected': 'true', maxlength: 5 }}, 'c1');
console.log(JSON.stringify({{ attrs: tab.attrs || {{}}, type: tab.type, className: tab.className }}));
""")
    assert out == {"attrs": {"aria-selected": "true", "maxlength": "5"}, "type": "button", "className": "on"}


def test_a_second_candidate_can_be_added_before_it_has_a_source() -> None:
    out = _node(f"""
{_guided("renderCandidateTabs")}
const window = {{ prompt: () => 'c2' }};
const renderWorkspace = () => renderCandidateTabs();
record = {{ candidates: {{ c1: {{}} }} }};
activeCandidate = 'c1';
renderCandidateTabs();
const tabs = () => $('candidates').children.map((b) => b.textContent);
$('candidates').children.at(-1).onclick();
const added = {{ active: activeCandidate, tabs: tabs() }};
record.candidates.c2 = {{}};       // its source arrived
renderCandidateTabs();
console.log(JSON.stringify({{ added, after: {{ active: activeCandidate, tabs: tabs() }} }}));
""")
    assert out["added"] == {"active": "c2", "tabs": ["c1", "c2", "+ candidate"]}
    assert out["after"] == out["added"]


def test_the_recorded_backdrop_is_the_one_the_form_shows() -> None:
    out = _node(f"""
{_guided("scenePanel", "stepShell")}
const stepMeta = () => ({{ about: '' }}); const checksList = () => null; const scoresLine = () => null;
const resultOf = (step) => (step === 'scene' ? {{ data: {{ scene: 'garden', shot: 'wide' }} }} : null);
const json = async () => [{{ name: 'ftl', title: 'F', built_in: true }}, {{ name: 'garden', title: 'G', built_in: true }}];
record = {{ face: {{}}, candidates: {{}} }};
const section = scenePanel();
await tick(); await tick();
const find = (id) => section.all((n) => n.id === id)[0];
console.log(JSON.stringify({{ scene: find('scene-name').value, shot: find('scene-shot').value }}));
""")
    assert out == {"scene": "garden", "shot": "wide"}


def test_keep_background_waits_for_scenes_and_never_clears_a_recorded_scene() -> None:
    """Keep background stays disabled while /scenes loads (and if /scenes fails), and submitting before the scene list
    populates keeps the recorded scene instead of posting null; once /scenes finishes, a recorded scene is preserved,
    plain background can still be chosen, an absent scene posts null, and a blocked step stays disabled."""
    out = _node(f"""
{_guided("scenePanel", "stepShell")}
const stepMeta = () => ({{ about: '' }}); const checksList = () => null; const scoresLine = () => null;
const reload = async () => {{}};
let sceneResult = {{ data: {{ scene: 'garden', shot: 'wide' }} }};
const resultOf = (step) => (step === 'scene' ? sceneResult : null);
const posted = [];
let scenesReply = later();
let failScenes = false;
const json = async (url, opts) => {{
  if (url === '/scenes') {{
    if (failScenes) throw new Error('scenes down');
    return scenesReply;
  }}
  posted.push(JSON.parse(opts.body));
  return {{}};
}};
const controls = (section) => ({{
  form: section.all((n) => n.tagName === 'FORM')[0],
  save: section.all((n) => n.tagName === 'BUTTON' && n.type === 'submit')[0],
  scene: section.all((n) => n.id === 'scene-name')[0],
  shot: section.all((n) => n.id === 'scene-shot')[0],
}});

// 1. /scenes in flight: submit is disabled; changing only shot and submitting still keeps the recorded scene.
record = {{ face: {{ scene: {{ status: 'advisory', blockers: ['bright-floor'] }} }}, candidates: {{}} }};
let c = controls(scenePanel());
const disabledWhileLoading = c.save.disabled;
c.shot.value = 'close';
await c.form.onsubmit({{ preventDefault() {{}} }});
const postedWhileLoading = posted.at(-1);

// /scenes finishes with garden present: submit enables, garden is selected, and choosing plain afterwards posts null.
scenesReply.resolve([{{ name: 'ftl', title: 'F', built_in: true }}, {{ name: 'garden', title: 'G', built_in: true }}]);
await tick(); await tick();
const enabledAfterLoad = !c.save.disabled;
await c.form.onsubmit({{ preventDefault() {{}} }});
const postedAfterLoad = posted.at(-1);
c.scene.value = '';
await c.form.onsubmit({{ preventDefault() {{}} }});
const postedPlain = posted.at(-1);

// 2. /scenes fails: submit stays disabled, and submitting still preserves the recorded scene / shot.
failScenes = true;
c = controls(scenePanel());
await tick(); await tick();
const disabledOnFailure = c.save.disabled;
await c.form.onsubmit({{ preventDefault() {{}} }});
const postedOnFailure = posted.at(-1);

// 3. Recorded scene confirmed absent in /scenes, and missing-with-blockers stays disabled even after /scenes loads.
failScenes = false;
scenesReply = Promise.resolve([{{ name: 'ftl', title: 'F', built_in: true }}]);
c = controls(scenePanel());
await tick(); await tick();
const enabledWhenAbsent = !c.save.disabled;
await c.form.onsubmit({{ preventDefault() {{}} }});
const postedWhenAbsent = posted.at(-1);

record = {{ face: {{ scene: {{ status: 'missing', blockers: ['pick is missing'] }} }}, candidates: {{}} }};
c = controls(scenePanel());
await tick(); await tick();
const disabledWhenBlocked = c.save.disabled;

console.log(JSON.stringify({{
  disabledWhileLoading, postedWhileLoading,
  enabledAfterLoad, postedAfterLoad, postedPlain,
  disabledOnFailure, postedOnFailure,
  enabledWhenAbsent, postedWhenAbsent,
  disabledWhenBlocked,
}}));
""")
    assert out == {
        "disabledWhileLoading": True,
        "postedWhileLoading": {"scene": "garden", "shot": "close"},
        "enabledAfterLoad": True,
        "postedAfterLoad": {"scene": "garden", "shot": "close"},
        "postedPlain": {"scene": None, "shot": "close"},
        "disabledOnFailure": True,
        "postedOnFailure": {"scene": "garden", "shot": "wide"},
        "enabledWhenAbsent": True,
        "postedWhenAbsent": {"scene": None, "shot": "wide"},
        "disabledWhenBlocked": True,
    }


@pytest.mark.parametrize("switched", [True, False], ids=["another-build", "same-build"])
def test_another_build_opened_while_the_scenes_load_gets_no_preview_from_this_one(switched: bool) -> None:
    """Build A's scene panel waits on /scenes; build B is opened: A's panel neither reads B's pick nor loads a head.
    Left on A, the same harness does load A's head: the empty answer is the guard's, not a path never reached."""
    opened = "buildId = 'other'; record = { face: {}, candidates: {}, picked: 'b1' };" if switched else ""
    out = _node(f"""
{_guided("scenePanel", "stepShell")}
const stepMeta = () => ({{ about: '' }}); const checksList = () => null; const scoresLine = () => null;
const resultOf = () => ({{ outputs: [{{ name: 'head' }}] }});
const scenes = later();
const json = () => scenes;
const shown = [];
const showHead = async (key, picked) => {{ shown.push(key); return null; }};
record = {{ face: {{}}, candidates: {{}}, picked: 'a1' }};
scenePanel();
{opened}   // B opened meanwhile, or not
scenes.resolve([]);
await tick(); await tick();
console.log(JSON.stringify(shown));
""")
    assert (out == []) is switched, out


def test_a_stale_scene_preview_never_steals_the_stage_from_a_newer_render() -> None:
    """A re-render of the same build (candidate switch, refresh, reload) replaces the scene panel: an earlier panel's
    late /scenes reply, in-flight showHead, or stale onchange must never attach the shared stage to a detached host or
    apply stale backdrop/shot settings."""
    out = _node(f"""
{_guided("scenePanel", "stepShell", "renderWorkspace", "resultOf", "restOf")}
{_function(GUIDED, "async function showHead(")}
const setConnected = (node, on) => {{
  if (!(node instanceof Node)) return;
  node.isConnected = on;
  for (const c of node.children) setConnected(c, on);
}};
const rawAppend = Node.prototype.append;
Node.prototype.append = function (...kids) {{
  rawAppend.call(this, ...kids);
  if (this.isConnected) for (const k of kids) setConnected(k, true);
}};
const rawReplace = Node.prototype.replaceChildren;
Node.prototype.replaceChildren = function (...kids) {{
  for (const c of this.children) setConnected(c, false);
  rawReplace.call(this, ...kids);
  if (this.isConnected) for (const k of kids) setConnected(k, true);
}};
$('steps').isConnected = true;

const stepMeta = () => ({{ about: '' }});
const checksList = () => null; const scoresLine = () => null;
const EVAL_STEPS = []; const renderCandidateTabs = () => {{}};
const stubPanel = () => el('p');
const sourcePanel = stubPanel; const portraitPanel = stubPanel; const buildPanel = stubPanel;
const evalPanel = stubPanel; const pickPanel = stubPanel; const savePanel = stubPanel;

const talkReady = Promise.resolve();
const loads = [];
const events = [];
class Stage {{
  attach(host) {{ this.host = host; events.push(['attach', host.tag, host.isConnected]); }}
  setRest() {{}}
  load(url) {{
    const done = later();
    loads.push(done);
    return done;
  }}
  poseButtons(bar) {{ events.push(['pose', bar.tag]); }}
  async setScene(name) {{ events.push(['scene', name]); }}
  setShot(name) {{ events.push(['shot', name]); }}
}}

const sceneReplies = [];
const json = () => {{ const p = later(); sceneReplies.push(p); return p; }};
const sceneList = [{{ name: 'ftl', title: 'F', built_in: true }}, {{ name: 'garden', title: 'G', built_in: true }}];
const makeRecord = (scene, shot, sha = 'aa') => ({{
  id: 'guide', name: 'Guide', picked: 'c1', face: {{}}, candidates: {{ c1: {{}} }},
  results: [
    {{ step: 'build', candidate: 'c1', outputs: [{{ name: 'head', sha256: sha }}] }},
    {{ step: 'scene', candidate: null, data: {{ scene, shot }} }},
  ],
}});
const tagCurrent = (label) => {{
  const host = $('steps').all((n) => n.className === 'stage')[0];
  const poses = $('steps').all((n) => n.className === 'poses')[0];
  const sel = $('steps').all((n) => n.id === 'scene-name')[0];
  host.tag = label; poses.tag = label;
  return {{ host, poses, sel }};
}};

// Case 1: two renders for the same build; render 2 finishes /scenes and showHead first, then render 1's /scenes arrives.
record = makeRecord('ftl', 'close');
renderWorkspace();
const r1 = tagCurrent('r1');
record = makeRecord('garden', 'wide');
renderWorkspace();
const r2 = tagCurrent('r2');

sceneReplies[1].resolve(sceneList);
await tick(); await tick();
loads[0].resolve(true);
await tick(); await tick();
const afterR2 = {{ host: stages.get('scene:guide/c1')?.host?.tag, events: events.splice(0) }};

sceneReplies[0].resolve(sceneList);
await tick(); await tick();
const afterStaleScenes = {{ host: stages.get('scene:guide/c1')?.host?.tag, events: events.splice(0) }};

// Case 2: render 3 starts a new head load (in flight); render 4 starts while render 3 awaits showHead;
// render 3's load resolves before render 4's /scenes arrives.
record = makeRecord('ftl', 'close', 'bb');
renderWorkspace();
const r3 = tagCurrent('r3');
sceneReplies[2].resolve(sceneList);
await tick(); await tick();
record = makeRecord('garden', 'wide', 'bb');
renderWorkspace();
const r4 = tagCurrent('r4');
events.splice(0);
loads[1].resolve(true);
await tick(); await tick();
const afterStaleLoad = {{ events: events.splice(0) }};

// Finish render 4, then fire a stale onchange from render 2's detached select.
sceneReplies[3].resolve(sceneList);
await tick(); await tick();
const afterR4 = {{ host: stages.get('scene:guide/c1')?.host?.tag, events: events.splice(0) }};
r2.sel.onchange?.();
await tick();
const afterStaleOnchange = {{ events: events.splice(0) }};

console.log(JSON.stringify({{ afterR2, afterStaleScenes, afterStaleLoad, afterR4, afterStaleOnchange }}));
""")
    assert out["afterR2"] == {
        "host": "r2",
        "events": [["attach", "r2", True], ["pose", "r2"], ["scene", "garden"], ["shot", "wide"]],
    }
    assert out["afterStaleScenes"] == {"host": "r2", "events": []}
    assert out["afterStaleLoad"] == {"events": []}
    assert out["afterR4"] == {
        "host": "r4",
        "events": [["attach", "r4", True], ["pose", "r4"], ["scene", "garden"], ["shot", "wide"]],
    }
    assert out["afterStaleOnchange"] == {"events": []}


@pytest.mark.parametrize(
    ("check", "shown"),
    [
        ({"name": "temples", "verdict": "advisory", "reason": "bare"}, "overruled"),
        ({"name": "temples", "verdict": "not_checked", "reason": "down", "required": False}, "overruled"),
        ({"name": "temples", "verdict": "refused", "reason": "no"}, ""),
        ({"name": "temples", "verdict": "failed", "reason": "crash"}, ""),
        ({"name": "temples", "verdict": "not_checked", "reason": "down", "required": True}, ""),
    ],
)
def test_only_a_check_the_server_lets_be_overruled_shows_overruled(check: dict, shown: str) -> None:
    """The page shows the server's verdicts: an overrule listed against a refusal or a failure is not a pass."""
    out = _node(f"""
{_guided("checksList")}
{"".join(line + chr(10) for line in GUIDED.splitlines() if line.startswith("const overrulable = "))}
const overrule = () => {{}};
const box = checksList({{ step: 'portrait', candidate: 'c1', checks: [{json.dumps(check)}],
  overruled: [{{ check: 'temples', reason: 'the hair covers it' }}] }});
const row = box.children[0];
console.log(JSON.stringify(row.children.map((c) => c.tagName === 'SPAN' && c.className.includes('badge') ? c.textContent : '').join('')));
""")
    assert out == shown


def test_a_pick_preview_starts_once_its_card_is_in_the_document() -> None:
    out = _node(f"""
{_guided("pickPanel", "stepShell", "renderWorkspace")}
const stepMeta = () => ({{ about: '' }}); const candidateState = () => ({{ steps: {{}} }}); const resultOf = () => null;
const EVAL_STEPS = []; const renderCandidateTabs = () => {{}};
const sourcePanel = () => el('p'); const portraitPanel = sourcePanel; const buildPanel = sourcePanel;
const evalPanel = sourcePanel; const scenePanel = sourcePanel; const savePanel = sourcePanel;
const shown = [];
const previewCandidate = async (name, host) => {{ shown.push([name, $('steps').all((n) => n === host).length]); }};
record = {{ id: 'guide', face: {{}}, candidates: {{ c1: {{ pick: [] }}, c2: {{ pick: [] }} }} }};
renderWorkspace();
renderWorkspace();
console.log(JSON.stringify(shown));
""")
    assert out == [["c1", 1], ["c2", 1], ["c1", 1], ["c2", 1]]


GUIDED_JOBS = "".join(line + "\n" for line in GUIDED.splitlines() if line.startswith("const POLL_"))


def _guided_async(*names: str) -> str:
    """guided.js's state and its async functions *names*, with a status line a test can listen to."""
    functions = "\n".join(_function(GUIDED, f"async function {n}(") for n in names)
    return _guided().replace("const status = ", "let status = ") + functions


def _show_head() -> str:
    """guided.js's showHead with a fake Stage whose loads the test answers, in the order it wants."""
    return (
        _guided("resultOf", "restOf")
        + """
const talkReady = Promise.resolve();
const loads = [];
class Stage {
  attach(host) { this.host = host; }
  setRest(set) { this.rest = set; }
  load(url, framing, format, { limits }) {
    const done = later();
    loads.push({ url, limits, stage: this, done });
    // as stage.js does: a load superseded by a later one on the same stage answers false
    const gen = (this.loads = (this.loads || 0) + 1);
    return done.then((ok) => ok && gen === this.loads);
  }
}
const head = (sha) => ({ step: 'build', candidate: 'c1', outputs: [{ name: 'head', sha256: sha }] });
"""
        + _function(GUIDED, "async function showHead(")
    )


def test_a_re_render_does_not_load_a_head_already_shown_or_on_its_way() -> None:
    """Each render calls showHead again: the same head (sha256, limits) is fetched once, and only the latest call
    gets the stage to pose. A rebuilt head, or another build's c1, is a new load (on its own stage for the build)."""
    out = _node(f"""
{_show_head()}
record = {{ results: [head('aa')] }};
const first = showHead('guide/c1', 'c1', 'host-1');
const second = showHead('guide/c1', 'c1', 'host-2');   // a re-render while the first load is in flight
await tick();
const inFlight = loads.length;
loads[0].done.resolve(true);
const [a, b] = [await first, await second];
const third = (await showHead('guide/c1', 'c1', 'host-3'))?.host;   // shown already: re-attached, not fetched
const cached = loads.length;
record = {{ results: [head('bb')] }};   // the head was built again
const rebuilt = showHead('guide/c1', 'c1', 'host-4');
await tick();
loads.at(-1).done.resolve(true);
const r = (await rebuilt)?.host;
buildId = 'other';
const elsewhere = showHead('other/c1', 'c1', 'host-5');
await tick();
loads.at(-1).done.resolve(true);
const e = await elsewhere;
console.log(JSON.stringify({{
  inFlight, firstOwns: a !== null, secondOwns: b === stages.get('guide/c1'), third, cached,
  rebuilt: r, loads: loads.length, other: e !== stages.get('guide/c1') && e?.host,
  urls: loads.map((l) => l.url),
}}));
""")
    assert out == {
        "inFlight": 1,
        "firstOwns": False,
        "secondOwns": True,
        "third": "host-3",
        "cached": 1,
        "rebuilt": "host-4",
        "loads": 3,
        "other": "host-5",
        "urls": [
            "/guided/guide/candidates/c1/head.zip",
            "/guided/guide/candidates/c1/head.zip",
            "/guided/other/candidates/c1/head.zip",
        ],
    }


def test_a_superseded_head_load_never_poses_the_stage() -> None:
    """Head aa's load answers after a rebuild asked for bb: the aa call gets nothing to pose, and a failed load is
    tried again at the next render rather than remembered as shown."""
    out = _node(f"""
{_show_head()}
record = {{ results: [head('aa')] }};
const old = showHead('guide/c1', 'c1', 'host-1');
await tick();
record = {{ results: [head('bb')] }};
const now = showHead('guide/c1', 'c1', 'host-2');
await tick();
loads[1].done.resolve(true);
loads[0].done.resolve(true);
const [o, n] = [await old, (await now)?.host];
record = {{ results: [head('cc')] }};
const failing = showHead('guide/c1', 'c1', 'host-3');
await tick();
const err = new Error('no head.zip');
loads[2].done.resolve(Promise.reject(err));
const why = await failing.then(() => 'loaded', (e) => e.message);
const retry = showHead('guide/c1', 'c1', 'host-4');
await tick();
console.log(JSON.stringify({{ old: o, now: n, why, loads: loads.length }}));
""")
    assert out == {"old": None, "now": "host-2", "why": "no head.zip", "loads": 4}


def test_a_disconnected_host_never_becomes_the_latest_show_head_caller() -> None:
    """A disconnected host calling showHead must not attach the stage or supersede a connected caller, and a host
    disconnected while the load is in flight gets nothing back."""
    out = _node(f"""
{_show_head()}
record = {{ results: [head('aa')] }};
const live = {{ id: 'live', isConnected: true }};
const detached = {{ id: 'detached', isConnected: false }};
const liveCall = showHead('scene:guide/c1', 'c1', live);
await tick();
const staleCall = showHead('scene:guide/c1', 'c1', detached);
loads[0].done.resolve(true);
const [gotLive, gotStale] = [await liveCall, await staleCall];
const liveHost = gotLive?.host?.id ?? null;
const hostAfterStale = stages.get('scene:guide/c1')?.host?.id ?? null;

record = {{ results: [head('bb')] }};
const going = {{ id: 'going', isConnected: true }};
const goingCall = showHead('scene:guide/c1', 'c1', going);
await tick();
going.isConnected = false;
loads[1].done.resolve(true);
const gotGoing = await goingCall;

console.log(JSON.stringify({{
  liveHost,
  hostAfterStale,
  staleOwns: gotStale !== null,
  goingOwns: gotGoing !== null,
}}));
""")
    assert out == {"liveHost": "live", "hostAfterStale": "live", "staleOwns": False, "goingOwns": False}


def test_a_build_opened_first_never_shows_under_the_one_opened_after() -> None:
    """Build a's record arrives after b's: it is dropped, and nothing of a's is drawn while b's routes are in use."""
    out = _node(f"""
{_guided_async("openBuild", "reload")}
{_function(GUIDED, "function dropStages(")}
{_function(GUIDED, "function keepRecorded(")}
const history = {{ replaceState() {{}} }};
const drawn = [];
const renderBuildList = () => {{}};
const renderWorkspace = () => drawn.push(record ? record.id : null);
const replies = {{}};
const json = (url) => (replies[url] ||= later());
record = {{ id: 'guide' }};
const a = openBuild('a');
const b = openBuild('b');
replies['/guided/b'].resolve({{ id: 'b' }});
await b;
replies['/guided/a'].resolve({{ id: 'a' }});
await a;
const opened = {{ buildId, record: record.id, drawn: [...drawn] }};
// A reload asked for under b, answered after c was opened.
replies['/guided'] = Promise.resolve({{ builds: [] }});
delete replies['/guided/b'];
const again = reload();
await tick();
const c = openBuild('c');
replies['/guided/b'].resolve({{ id: 'b' }});
await again;
// Before c's own record comes: b's late reload must not have taken c's view, nor drawn b under it.
const stale = {{ buildId, record: record ? record.id : null, drawn: drawn.slice(opened.drawn.length) }};
replies['/guided/c'].resolve({{ id: 'c' }});
await c;
console.log(JSON.stringify({{ opened, stale, buildId, record: record.id }}));
""")
    assert out["opened"] == {"buildId": "b", "record": "b", "drawn": [None, None, "b"]}
    assert out["stale"] == {"buildId": "c", "record": None, "drawn": [None]}  # b's late reply dropped
    assert (out["buildId"], out["record"]) == ("c", "c")


def test_a_job_is_followed_until_it_ends_however_long_it_runs() -> None:
    out = _node(f"""
{GUIDED_JOBS}{_guided_async("pollJob")}
const sleep = null;
let looks = 0; const waits = [];
const json = async (url) => {{
  looks += 1;
  if (looks % 7 === 0) throw new Error('a look that failed');
  return {{ id: 'j', state: looks < 2000 ? 'running' : 'done', url }};
}};
const done = await pollJob({{ id: 'j', state: 'queued' }}, 'guide', async (ms) => {{ waits.push(ms); }});
console.log(JSON.stringify({{ done, looks, first: waits[0], most: Math.max(...waits) }}));
""")
    assert out["done"] == {"id": "j", "state": "done", "url": "/guided/guide/jobs/j"}
    assert out["looks"] == 2000 and out["first"] == 400 and out["most"] == 5000


def test_a_job_lost_sight_of_still_reloads_the_page() -> None:
    """The server stops answering: the page says the job may still be running and shows what it can."""
    out = _node(f"""
{GUIDED_JOBS}{_guided_async("pollJob", "runJob")}
const said = []; let reloads = 0;
status = (text, bad) => said.push([text, !!bad]);
const sleep = async () => {{}};
const reload = async () => {{ reloads += 1; }};
const json = async (url) => {{
  if (url === '/start') return {{ id: 'j', state: 'queued', kind: 'build' }};
  throw new Error('unreachable');
}};
const done = await runJob('/start');
console.log(JSON.stringify({{ done, reloads, last: said.at(-1) }}));
""")
    assert out["done"] is None and out["reloads"] == 1
    assert out["last"] == ["lost sight of the job, which may still be running: unreachable", True]


def test_a_rest_set_list_that_failed_is_asked_for_again() -> None:
    """One failed GET /expressions is not kept for the page's life: the next call asks again, and that answer stays."""
    source = (PAGE / "stage.js").read_text(encoding="utf-8")
    out = _node(f"""
let setsCache = null;
let asked = 0;
const answers = [() => Promise.reject(new Error('down')), () => Promise.resolve({{ ok: true, json: () => ({{ sets: ['warm'] }}) }})];
globalThis.fetch = () => answers[Math.min(asked++, 1)]();
{_function(source, "function restSets(")}
const first = await restSets();
const second = await restSets();
const third = await restSets();
console.log(JSON.stringify([first, second, third, asked]));
""")
    assert out == [None, {"sets": ["warm"]}, {"sets": ["warm"]}, 2]


def test_a_review_whose_model_fails_to_load_shows_nothing_of_the_face_before() -> None:
    """X reviewed, then Y's model is refused: the modal says so, and X's name, buttons and pickers are gone.

    ``posed`` is the history: buttons were made for X and never for Y. ``buttons`` is what is left on screen."""
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _reviews(
        source,
        """
const x = openReview({ id: 'x' }); await tick(); loads[0].resolve(); await x;
const before = $('m-poses').children.length;
stage.load = () => Promise.reject(new Error('the model is refused'));
await openReview({ id: 'y' });
""",
        extra="{ before, buttons: $('m-poses').children.length }",
    )
    assert out == {"name": "y: did not load", "posed": ["x"], "loads": ["x"], "side": False,
                   "said": ["the model is refused"], "before": 1, "buttons": 0}  # fmt: skip


def test_one_odd_screens_reply_does_not_end_the_watching() -> None:
    """A /screens reply without ``screens`` still schedules the next look, and reads as no screen."""
    faces = (PAGE / "faces.js").read_text(encoding="utf-8")
    screen = (PAGE / "screen.js").read_text(encoding="utf-8")
    out = _node(f"""
const line = document.createElement('div'); line.dataset.face = 'f';
document.querySelectorAll = () => [line];
const json = async () => ({{ server_ok: true }});
const timers = []; const setTimeout = (f, ms) => {{ timers.push(ms); return timers.length; }}; const clearTimeout = () => {{}};
let screensTimer = null;
{_function(screen, "function screensText(")}
{_function(faces, "async function watchScreens(")}
const why = await watchScreens().then(() => null, (err) => err.constructor.name);
console.log(JSON.stringify([why, timers, line.textContent]));
""")
    assert out == [None, [4000], "No screen watching"]


def test_a_broadcast_still_is_taken_again_when_the_face_is_re_exported() -> None:
    """A still is kept across polls only while the face's look holds: a re-export (a new look) is asked for again."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const asked = [];
const still = async (id) => {{ asked.push(id); return `still-${{asked.length}}`; }};
const stills = new Map();
{_function(source, "function stillOf(")}
const a = {{ id: 'a', look: 'v1' }};
const alias = {{ id: 'x', kind: 'alias', face: 'a', look: 'v1' }};
await stillOf(a).ready; await stillOf(a).ready; await stillOf(alias).ready;
const before = stillOf(a).url;
await stillOf({{ ...a, look: 'v2' }}).ready;   // the editor exported it again
console.log(JSON.stringify({{ asked, before, after: stillOf({{ ...a, look: 'v2' }}).url }}));
""")
    assert out == {"asked": ["a", "a"], "before": "still-1", "after": "still-2"}


def test_a_tts_url_typed_by_hand_is_not_put_back_to_the_voice_s_service() -> None:
    """A listed voice picked, then another TTS URL typed: the change handler (given its event) keeps the URL typed."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const store = {{ get: (k, f) => f, set() {{}} }};
let state = {{ tts_voice: '' }};
const updateCli = () => {{}};
const miso = {{ tts_url: 'http://miso', default: true, voices: [{{ name: '1' }}] }};
const json = async (url) => (url === '/voices/all' ? {{ services: [miso] }} : {{ voices: [{{ name: 'a' }}], listed: true }});
globalThis.setTimeout = () => 0; globalThis.clearTimeout = () => {{}};
let voicesFor = null; let face = '';
let configured = null; let typedService = null; let services = [];
const OTHER = '\\u0001other'; const AT = '\\u0002'; const VOICES_RETRY_MS = 0; let voicesRetry = null;
const faceVoice = () => null;
{_function(source, "function wantedVoice(")}
{_function(source, "function selectVoice(")}
{_function(source, "function followVoice(")}
{_function(source, "function fillVoices(")}
{_function(source, "async function loadVoices(")}
const splitValue = (v) => (v.includes(AT) ? [v.slice(0, v.indexOf(AT)), v.slice(v.indexOf(AT) + 1)] : ['', v]);
const host = (url) => url;
$('tts').value = 'http://miso'; await loadVoices();
$('voice').value = 'http://miso' + AT + '1';
$('tts').value = 'http://other';
await loadVoices({{ type: 'change', target: $('tts') }});   // what addEventListener('change', loadVoices) passed
console.log(JSON.stringify({{ tts: $('tts').value, voice: $('voice').value }}));
""")
    assert out == {"tts": "http://other", "voice": ""}


def test_a_transcript_typed_before_a_repaint_is_committed_when_left() -> None:
    """Typed, then a repaint replaces the textarea (whose 'change' then never fires): leaving it commits the text."""
    out = _node(f"""
{CLIPS}
const checked = [];
check = (clip) => checked.push(clip.key);
paintClips();
const typing = areas()[1];
typing.focus();
typing.value = 'Hello there.';
typing.dispatch('input');
paintClips();   // another clip's check ends
areas()[1].dispatch('blur');
areas()[1].dispatch('blur');   // twice, or after a 'change': checked once
console.log(JSON.stringify({{ committed: clips[1].transcript, draft: clips[1].draft ?? null, checked }}));
""")
    assert out == {"committed": "Hello there.", "draft": None, "checked": ["b"]}


def test_make_waits_for_the_set_s_verdict_and_never_goes_on_without_one() -> None:
    """While the set is assessed, or when its assessment failed, Make stays disabled: no verdict is not a pass."""
    out = _node(f"""
{VOICES_HELPERS}
let state = {{ can_make: true }};
let setReport = {{ verdict: 'good' }};
const clips = [{{ use: true, transcript: 'One.', report: {{ verdict: 'good' }} }}];
$('v-source').value = 'generated'; $('v-id').value = 'warm'; $('v-name').value = 'Warm'; $('v-confirm').checked = true;
$('v-generator').value = 'miso speaker 1';
{_function(VOICES, "function paintMake(")}
const seen = [];
paintMake(); seen.push($('v-make').disabled);
setReport = null;   // asked for again, or the ask failed
paintMake(); seen.push($('v-make').disabled, $('v-note').textContent);
console.log(JSON.stringify(seen));
""")
    assert out[:2] == [False, True] and "not assessed" in out[2]


def test_make_asks_for_what_the_chosen_source_must_name() -> None:
    """Generated names what made it; consented names the speaker and the release's sha256: Make waits for each, as
    the server's provenance() would refuse without it."""
    out = _node(f"""
{VOICES_HELPERS}
let state = {{ can_make: true }};
let setReport = {{ verdict: 'good' }};
const clips = [{{ use: true, transcript: 'One.', report: {{ verdict: 'good' }} }}];
$('v-id').value = 'warm'; $('v-name').value = 'Warm'; $('v-confirm').checked = true;
{_function(VOICES, "function paintMake(")}
const seen = [];
const look = () => seen.push([$('v-make').disabled, $('v-note').textContent]);
$('v-source').value = 'generated'; paintMake(); look();
$('v-generator').value = 'miso speaker 1'; paintMake(); look();
$('v-source').value = 'consented'; paintMake(); look();
$('v-speaker').value = 'A. Person'; paintMake(); look();
$('v-release').value = 'ab'.repeat(32); paintMake(); look();
console.log(JSON.stringify(seen));
""")
    assert [disabled for disabled, _ in out] == [True, False, True, True, False]
    assert "what made the voice" in out[0][1] and "consenting speaker" in out[2][1] and "sha256" in out[3][1]


def test_a_preview_of_a_candidate_without_a_rest_set_does_not_keep_another_build_s() -> None:
    """Build B's c1, with no fitted rest set, is not shown with build A's c1's (a stage per build and candidate)."""
    source = (PAGE / "guided.js").read_text(encoding="utf-8")
    restOf = _function(source, "function restOf(") if "function restOf(" in source else ""
    out = _node(f"""
const enc = encodeURIComponent; const talkReady = Promise.resolve();
const stages = new Map(); let buildId = 'a';
class Stage {{ constructor() {{ this.rest = null; }} attach() {{}} setRest(set) {{ this.rest = set; }} async load() {{}} poseButtons() {{}} }}
const head = {{ outputs: [{{ name: 'head' }}] }};
let results = {{ build: head, rest: {{ data: {{ weights: {{ mouthSmileLeft: 0.3 }}, life: 0.8 }} }} }};
const resultOf = (step) => results[step] ?? null;
{restOf}
{_function(source, "async function showHead(")}
{_function(source, "async function previewCandidate(")}
await previewCandidate('c1', {{}}, {{}}, true);
const before = stages.get('a/c1').rest;
buildId = 'b'; results = {{ build: head }};   // another build's c1: built, its rest not fitted
await previewCandidate('c1', {{}}, {{}}, true);
console.log(JSON.stringify([before, stages.get('b/c1').rest]));
""")
    assert out == [{"weights": {"mouthSmileLeft": 0.3}, "life": 0.8}, None]


def _stage(*heads: str) -> str:
    """Stage's methods named by *heads* (``"  dropBox(box) {"``), as a class to build a stand-in from."""
    source = (PAGE / "stage.js").read_text(encoding="utf-8")
    methods = [_function(source, head) for head in heads]
    body = "\n".join(methods).replace("await import('./viewer/splat.js')", "splatModule")
    return "class Stage {\n" + body + "\n}\n"


_STAGE_PRELUDE = r"""
Node.prototype.prepend = function (k) { this.children.unshift(k); k.parent = this; };
Node.prototype.remove = function () { this.removed = true; };
document.body = new Node('body');
const THREE = { Color: class { constructor(c) { this.color = c; } } };
class Motion { constructor(o) { this.o = o; } }
const oneSplatAtATime = (f) => f();
const dispose = () => {};
"""


def test_a_splat_load_superseded_by_one_that_fails_early_shows_the_canvas_again() -> None:
    """Splat A hides the canvas and waits on its head; B's zip is refused before B takes the stage; A comes back
    stale. Nothing is drawing then: the canvas is shown again rather than left hidden over an empty stage."""
    out = _node(
        _STAGE_PRELUDE
        + _stage(
            "  async loadSplat(",
            "  dropSplat() {",
            "  dropBox(box) {",
            "  dropBackdrop() {",
        )
        + r"""
const created = later();
const splatModule = {
  readSkin: (url) => (url === 'b' ? Promise.reject(new Error('not a head')) : Promise.resolve({ budget: 1 })),
  SplatHead: { create: () => created },
  jawCap: () => 1, jawKnee: () => 1,
};
const s = new Stage();
Object.assign(s, { loads: 0, host: null, splat: null, splatBox: null, backdrop: null, scene: {}, targets: new Map(),
  pivot: { children: [], clear() {} }, look: { tintRims() {} }, renderer: { domElement: { style: { display: '' } } } });
const a = s.loadSplat('a', {}, ++s.loads, null);
await tick();
const hidden = s.renderer.domElement.style.display;
const b = s.loadSplat('b', {}, ++s.loads, null).catch((err) => err.message);
const refused = await b;
created.resolve({ dispose() { this.gone = true; } });
const shown = await a;
console.log(JSON.stringify([hidden, refused, shown, s.renderer.domElement.style.display, s.splatBox]));
"""
    )
    assert out == ["none", "not a head", False, "", None]


def test_a_splat_load_superseded_by_one_that_took_the_stage_leaves_the_later_one_alone() -> None:
    """Splat A waits on its head while B takes the stage: A coming back stale removes only its own box."""
    out = _node(
        _STAGE_PRELUDE
        + _stage(
            "  async loadSplat(",
            "  dropSplat() {",
            "  dropBox(box) {",
            "  dropBackdrop() {",
        )
        + r"""
const heads = { a: later(), b: later() };
let asking = null;
const splatModule = {
  readSkin: (url) => { asking = url; return Promise.resolve({ budget: 1 }); },
  SplatHead: { create: () => heads[asking] },
  jawCap: () => 1, jawKnee: () => 1,
};
const s = new Stage();
Object.assign(s, { loads: 0, host: null, splat: null, splatBox: null, backdrop: null, scene: {}, targets: new Map(),
  pivot: { children: [], clear() {} }, look: { tintRims() {} }, renderer: { domElement: { style: { display: '' } } } });
const a = s.loadSplat('a', {}, ++s.loads, null);
await tick();
const boxA = s.splatBox;
const b = s.loadSplat('b', {}, ++s.loads, null);
await tick();
const boxB = s.splatBox;
heads.a.resolve({ dispose() {} });
const shownA = await a;
const stillB = s.splatBox === boxB && !boxB.removed && boxA.removed && s.renderer.domElement.style.display === 'none';
heads.b.resolve({ dispose() {} });
console.log(JSON.stringify([shownA, stillB, await b]));
"""
    )
    assert out == [False, True, True]


def test_a_scene_chosen_on_a_splat_head_frees_the_mesh_backdrop() -> None:
    """A splat head draws its own backdrop: the mesh one is disposed and cleared, not kept to come back stale."""
    out = _node(
        _STAGE_PRELUDE
        + _stage("  async setScene(name) {", "  dropBackdrop() {")
        + r"""
const tints = []; const asked = [];
const s = new Stage();
const old = { disposed: false, dispose() { this.disposed = true; } };
Object.assign(s, { backdrop: old, scene: { background: 'beach texture' },
  look: { summary: { quality: 'medium' }, tintRims: (t) => tints.push(t) },
  splat: { setScene: async (name) => { asked.push(name); } } });
await s.setScene('forest');
console.log(JSON.stringify([old.disposed, s.backdrop, s.scene.background.color, tints, asked]));
"""
    )
    assert out == [True, None, "#101216", [None], ["forest"]]


def test_a_mesh_backdrop_that_finishes_after_a_splat_load_is_not_kept() -> None:
    """The mesh backdrop was asked for first. A splat load takes the stage while it is still fetching: the mesh
    is dropped, and the splat is asked for that scene. It is not installed underneath, where nothing draws it."""
    out = _node(
        _STAGE_PRELUDE
        + _stage("  async setScene(name) {", "  dropBackdrop() {")
        + r"""
const gate = later();
const disposed = [];
const asked = [];
const Backdrop = { create: async () => {
  s.splat = { setScene: async (name) => { asked.push(name); } };
  s.sceneLoads += 1;   // loadSplat drops the mesh backdrop and bumps the count once
  await gate;
  return { dispose() { disposed.push('made'); }, texture: 'tex', meta: { tint: 't' }, setSize() {} };
}};
const s = new Stage();
Object.assign(s, { splat: null, backdrop: null, scene: {}, sceneLoads: 0,
  look: { summary: { quality: 'medium' }, tintRims() {} },
  renderer: { domElement: { width: 1, height: 1 } } });
const pending = s.setScene('forest');
await tick();
gate.resolve();
await pending;
console.log(JSON.stringify([disposed, asked, s.backdrop]));
"""
    )
    assert out == [["made"], ["forest"], None]


def test_a_still_of_a_live_mesh_stage_puts_its_size_back() -> None:
    """snapshot() draws at 240x288; an attached stage goes back to its host's size and aspect afterwards."""
    out = _node(
        _STAGE_PRELUDE
        + "globalThis.window = { devicePixelRatio: 1 };\n"
        + _stage(
            "  snapshot(width",
            "  resize() {",
        )
        + r"""
const sizes = [];
const s = new Stage();
Object.assign(s, { splat: null, neck: null, backdrop: null, targets: new Map(), restWeights: {},
  host: { getBoundingClientRect: () => ({ width: 800, height: 600 }) },
  pivot: { rotation: { set() {} } },
  camera: { aspect: 0, updateProjectionMatrix() {} },
  look: { setSize: (w, h) => sizes.push(['look', w, h]), render() {} },
  renderer: { setPixelRatio() {}, setSize: (w, h) => sizes.push(['renderer', w, h]),
    domElement: { toDataURL: () => 'data:still' } } });
const still = s.snapshot();
console.log(JSON.stringify([still, s.camera.aspect, sizes.at(-2), sizes.at(-1)]))
"""
    )
    assert out[0] == "data:still"
    assert out[1] == pytest.approx(800 / 600)
    assert out[2:] == [["renderer", 800, 600], ["look", 800, 600]]


def test_a_reload_follows_the_broadcast_still_running_not_the_one_that_finished() -> None:
    """state.jobs can list a finished broadcast first. A reload follows the one that is still running."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    start = source.index("// A broadcast already running")
    snippet = source[start : source.index("setInterval(refresh", start)]
    out = _node(f"""
const finished = {{ id: 'old', kind: 'say', face: 'f', summary: 'bye', state: 'done', events: [], files: [] }};
const live = {{ id: 'live', kind: 'say', face: 'f', summary: 'hi', state: 'running', events: [], files: [] }};
let state = {{ jobs: [finished, live] }};
let job = null;
const followed = [];
function renderJob() {{}}
function follow(id) {{ followed.push(id); }}
{snippet}
console.log(JSON.stringify({{ id: job && job.id, followed }}));
""")
    assert out == {"id": "live", "followed": ["live"]}


def test_a_lost_start_reply_checks_whether_the_broadcast_is_already_playing() -> None:
    """An HTTP error is a refusal and Send comes back. A reply that never arrives may mean the broadcast
    started: Send stays off until /broadcast/state shows one running, and that one is followed."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const refresh = () => {{}}; const loadRecordings = () => {{}};
globalThis.setTimeout = () => 0;
let job = null; let face = 'f';
const calls = [];
const running = {{ id: 'j1', kind: 'say', face: 'f', summary: 'hi', state: 'running', events: [], files: [] }};
const json = async (url) => {{
  calls.push(url);
  if (url === '/broadcast/state') return {{ jobs: [running] }};
  return running;
}};
{_function(source, "function renderJob(")}
{_function(source, "async function follow(")}
{_function(source, "async function start(")}
{_function(source, "async function findStarted(")}
const buttons = () => ['send', 'stop'].map((b) => $(b).disabled);
await start(async () => {{ const err = new Error('no'); err.status = 403; throw err; }});
const refused = {{ state: job.state, buttons: buttons(), calls: calls.slice() }};
calls.length = 0;
await start(async () => {{ throw new Error('Failed to fetch'); }});
console.log(JSON.stringify({{ refused, lost: {{ state: job.state, id: job.id, buttons: buttons(), calls }} }}));
""")
    assert out["refused"] == {"state": "refused", "buttons": [False, True], "calls": []}
    assert out["lost"]["state"] == "running" and out["lost"]["id"] == "j1"
    assert out["lost"]["buttons"] == [True, False]
    assert "/broadcast/state" in out["lost"]["calls"]


def test_a_lost_start_the_editor_cannot_answer_for_is_asked_after_until_it_can() -> None:
    """With the editor unreachable there is no job id: Stop stays off (there is nothing to name), Send too, and
    /broadcast/state is asked again until it says whether the broadcast is playing."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const refresh = () => {{}}; const loadRecordings = () => {{}};
const LOST_POLL_MS = 5000;
const timers = [];
globalThis.setTimeout = (fn, ms) => timers.push([fn, ms]);
let job = null; let face = 'f';
let up = false;
const json = async (url) => {{
  if (!up) throw new Error('Failed to fetch');
  return {{ jobs: [] }};
}};
{_function(source, "function renderJob(")}
{_function(source, "async function follow(")}
{_function(source, "async function start(")}
{_function(source, "async function findStarted(")}
const buttons = () => ['send', 'stop'].map((b) => $(b).disabled);
await start(async () => {{ throw new Error('Failed to fetch'); }});
const lost = {{ state: job.state, buttons: buttons(), next: timers.map((t) => t[1]) }};
up = true;
await timers.shift()[0]();
console.log(JSON.stringify({{ lost, ended: {{ state: job.state, buttons: buttons(), left: timers.length }} }}));
""")
    assert out["lost"] == {"state": "lost", "buttons": [True, True], "next": [5000]}
    assert out["ended"] == {"state": "refused", "buttons": [False, True], "left": 0}


def test_a_service_listed_without_a_voices_array_is_asked_again_not_a_crash() -> None:
    """A down or loading service may come as ``{tts_url, reason}`` alone: the count reads it as none, and the
    cold-service retry is still scheduled (as for a typed URL whose reply has no list)."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const store = {{ get: (k, f) => f, set() {{}} }};
let state = {{ tts_voice: '' }};
const updateCli = () => {{}};
const miso = {{ tts_url: 'http://miso', default: true, voices: [{{ name: '1' }}] }};
const json = async (url) => (url === '/voices/all' ? {{ services: [miso, {{ tts_url: 'http://xtts', reason: 'down' }}] }} : {{ engine: 'x' }});
const timers = []; globalThis.setTimeout = (fn) => timers.push(fn); globalThis.clearTimeout = () => {{}};
let voicesFor = null; let face = '';
let configured = null; let typedService = null; let services = [];
const OTHER = '\\u0001other'; const AT = '\\u0002'; const VOICES_RETRY_MS = 0; let voicesRetry = null;
const faceVoice = () => null;
{_function(source, "function wantedVoice(")}
{_function(source, "function selectVoice(")}
{_function(source, "function followVoice(")}
{_function(source, "function fillVoices(")}
{_function(source, "async function loadVoices(")}
const splitValue = (v) => (v.includes(AT) ? [v.slice(0, v.indexOf(AT)), v.slice(v.indexOf(AT) + 1)] : ['', v]);
const host = (url) => url;
$('tts').value = 'http://miso'; await loadVoices();
const listed = {{ title: $('voice').title, retries: timers.length }};
voicesFor = null; $('tts').value = 'http://typed'; await loadVoices();   // a typed URL whose reply has no list
console.log(JSON.stringify({{ ...listed, typedTitle: $('voice').title, typedRetries: timers.length }}));
""")
    assert out == {
        "title": "1 voices from 2 service(s)",
        "retries": 1,
        "typedTitle": "1 voices from 3 service(s)",
        "typedRetries": 2,
    }


def test_a_broadcast_whose_polls_stop_answering_keeps_stop_on_and_send_off() -> None:
    """Ten failed polls say nothing about the broadcast, which may still speak: Stop stays usable and Send off, the
    page goes on asking (slower), and a later answer that it ended frees Send."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const timers = []; globalThis.setTimeout = (fn, ms) => timers.push([fn, ms]);
const refresh = () => {{}}; const loadRecordings = () => {{}};
const LOST_POLL_MS = 5000;
let job = {{ id: 'j', kind: 'say', face: 'f', summary: 's', state: 'running', events: [] }};
let answer = null;
const json = async () => {{ if (answer) return answer; throw new Error('the editor does not answer'); }};
{_function(source, "function renderJob(")}
{_function(source, "async function follow(")}
const buttons = () => ['send', 'stop'].map((b) => $(b).disabled);
await follow('j');
while (timers.length && timers[0][1] === 1000) await timers.shift()[0]();
const lost = {{ state: job.state, buttons: buttons(), next: timers.map((t) => t[1]) }};
await timers.shift()[0]();   // still no answer: one error line, not one per poll
const errors = job.events.filter((e) => e.kind === 'error').length;
answer = {{ id: 'j', kind: 'say', face: 'f', summary: 's', state: 'done', events: [] }};
await timers.shift()[0]();
console.log(JSON.stringify({{ lost, errors, ended: {{ state: job.state, buttons: buttons(), left: timers.length }} }}));
""")
    assert out == {
        "lost": {"state": "lost", "buttons": [True, False], "next": [5000]},
        "errors": 1,
        "ended": {"state": "done", "buttons": [False, True], "left": 0},
    }


def test_a_broadcast_the_editor_no_longer_knows_is_given_up_and_frees_send() -> None:
    """A 404 for the broadcast (the editor restarted, and keeps broadcasts only while it runs) is final: no later
    poll answers, so the page stops asking, says why, and frees Send. Any other failure is still a missed poll."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const timers = []; globalThis.setTimeout = (fn, ms) => timers.push([fn, ms]);
let refreshed = 0; const refresh = () => {{ refreshed += 1; }}; const loadRecordings = () => {{}};
const LOST_POLL_MS = 5000;
let job = {{ id: 'j', kind: 'say', face: 'f', summary: 's', state: 'running', events: [] }};
let status = 503;
const json = async () => {{ throw Object.assign(new Error(status === 404 ? 'no such broadcast' : 'busy'), {{ status }}); }};
{_function(source, "function renderJob(")}
{_function(source, "async function follow(")}
const buttons = () => ['send', 'stop'].map((b) => $(b).disabled);
await follow('j');
const missed = {{ state: job.state, next: timers.map((t) => t[1]) }};
status = 404;
await timers.shift()[0]();
const said = job.events.map((e) => e.text);
console.log(JSON.stringify({{ missed, gone: {{ state: job.state, buttons: buttons(), left: timers.length, refreshed }}, said }}));
""")
    assert out["missed"] == {"state": "running", "next": [1000]}
    assert out["gone"] == {"state": "gone", "buttons": [False, True], "left": 0, "refreshed": 1}
    assert out["said"] == [
        "The editor no longer knows this broadcast (no such broadcast): it restarted since. Check the screens."
    ]


def test_a_refusal_carries_its_http_status() -> None:
    """json() puts the reply's status on the Error, so a caller can tell "no such thing" from "not now"."""
    json_ = _function(_REACH_JS, "async function json(")
    out = _node(
        json_
        + """
globalThis.fetch = async () => ({ ok: false, status: 404, statusText: 'Not Found', json: async () => ({ detail: 'no such broadcast' }) });
try { await json('/broadcast/j'); } catch (err) { console.log(JSON.stringify({ message: err.message, status: err.status })); }
"""
    )
    assert out == {"message": "no such broadcast", "status": 404}


def test_a_revoked_voice_awaiting_deletion_is_not_an_orphan_or_offered_to_try() -> None:
    """A clone whose delete the TTS service has not confirmed is outstanding. It is not also a voice with no
    record, and it is not in the Try picker. A clone that really has no record still is."""
    source = (PAGE / "voices.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const store = {{ get() {{ return ''; }}, set() {{}} }};
const paintMake = () => {{}};
const verdictClass = () => '';
let state;
const statePayload = {{
  tts_url: 'http://tts', retries: true,
  voices: [{{ id: 'kept', name: 'Kept', delivery: 'live', source: {{ kind: 'own' }}, check: {{ verdict: 'good', speech_seconds: 1 }}, created: 0 }}],
  outstanding: [{{ id: 'gone', tts: 'http://tts', reason: 'revoked' }}],
}};
const listed = {{ listed: true, voices: [{{ name: 'clone:gone', description: 'Gone' }}, {{ name: 'clone:other', description: 'Other' }}] }};
const json = async (url) => url === '/voices' ? listed : statePayload;
{_function(source, "async function refresh(")}
await refresh();
const options = [...$('try-voice').options].map((o) => o.value);
const noRecord = $('voices').all((n) => n.textContent === 'no record').length;
console.log(JSON.stringify({{ options, noRecord }}));
""")
    assert out["options"] == ["kept", "clone:other"]
    assert out["noRecord"] == 1


def test_the_press_that_leaves_a_transcript_still_clicks_what_it_pressed() -> None:
    """The press takes the focus, which commits the transcript and repaints: the button pressed must still be on the
    page when it is released, or the browser sends it no click."""
    out = _node(f"""
{CLIPS}
check = () => paintClips();   // as the page's does, before it asks the server
const removes = () => $('clips').all((n) => n.textContent === 'Remove');
paintClips();
const typing = areas()[1];
typing.focus(); typing.value = 'Hello there.'; typing.dispatch('input');
const button = removes()[0];
pressStarts({{ button: 0 }});
typing.dispatch('change'); typing.dispatch('blur');
const kept = removes()[0] === button;
pressStops(); pressStarts({{ button: 0 }}); pressStops();   // a tap: its mouse events come after its pointer ones
await Promise.resolve();
const clicked = removes()[0] === button;
if (clicked) button.onclick();
await new Promise((r) => setTimeout(r, 5));
console.log(JSON.stringify({{ kept, clicked, left: clips.map((c) => [c.key, c.transcript]), cards: areas().length, waits: pressed }}));
""")
    assert out == {"kept": True, "clicked": True, "left": [["b", "Hello there."]], "cards": 1, "waits": False}


@pytest.mark.parametrize("reloads", [True, False])
def test_a_voice_made_says_so_after_the_page_reloads_its_list(reloads: bool) -> None:
    """refresh() repaints the form, note and all; and a reload that fails is not a voice that was not made."""
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}) => Object.assign(document.createElement(tag), props);
const post = async (url, body) => ({{ id: body.id, check: {{ speech_seconds: 9, verdict: 'good' }} }});
const refresh = async () => {{
  if (!{json.dumps(reloads)}) throw new Error('HTTP 500');
  $('v-note').textContent = ''; $('v-make').disabled = false;   // as its paintMake() leaves a form that is still valid
}};
const source = () => ({{ kind: 'own' }});
const clips = [];
{_function(VOICES, "async function make(")}
$('v-id').value = 'v';
await make();
console.log(JSON.stringify({{ note: $('v-note').textContent, again: !$('v-make').disabled, pick: $('try-voice').value }}));
""")
    assert out["note"].startswith("Made v: 9s of speech, good.")
    assert ("did not reload (HTTP 500)" in out["note"]) is not reloads
    assert out["again"] is False  # the same id a second time
    assert out["pick"] == ("v" if reloads else "")


def test_making_a_voice_sends_each_generated_candidate_s_generator() -> None:
    """The record keeps what made each generated clip only if the page sends it (and sends none for a recorded one)."""
    source = (PAGE / "voices.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const sent = [];
const post = async (url, body) => {{ sent.push(body); return {{ id: body.id, check: {{ speech_seconds: 1, verdict: 'good' }} }}; }};
const refresh = async () => {{}};
const source = () => ({{ kind: 'generated' }});
const clips = [
  {{ sha: 'a', name: 'candidate-1.wav', transcript: 't', generated: true, generator: 'http://tts speaker 3', use: true, report: {{}} }},
  {{ sha: 'b', name: 'me.wav', transcript: 't', generated: false, use: true, report: {{}} }},
];
{_function(source, "async function make(")}
$('v-id').value = 'v';
await make();
console.log(JSON.stringify(sent[0].clips.map((c) => c.generator ?? null)));
""")
    assert out == ["http://tts speaker 3", None]


def _command_line(text: str, file_name: str) -> list[str]:
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    return _node(f"""
const $ = (id) => document.getElementById(id);
const store = {{ set() {{}} }};
let state = {{ server: 'http://127.0.0.1:8109', tts_url: '' }};
let face = 'holly';
const chosenVoice = () => ({{ voice: '' }});
const params = () => ({{}});
{source[source.index("const shell = ") : source.index("let state = ")]}
{_function(source, "function updateCli(")}
$('text').value = {json.dumps(text)};
$('file').files = [{{ name: {json.dumps(file_name)} }}];
$('pause').value = '300'; $('tidy').checked = true;
updateCli();
console.log(JSON.stringify([$('cli').value, $('push-cli').value]));
""")  # type: ignore[return-value]


def test_the_copied_say_and_push_commands_keep_text_and_file_starting_with_a_dash() -> None:
    """Text such as "-1 degrees outside" and a file named "-take.wav" reach the CLI as the text and the file,
    not as options: the command the page offers parses back to the form."""
    import shlex

    import typer

    from argus_mask.cli import app

    say_line, push_line = _command_line("-1 degrees outside", "-take.wav")
    commands = typer.main.get_command(app).commands  # type: ignore[attr-defined]
    say = shlex.split(say_line)
    assert say[:2] == ["argus-mask", "say"]
    params = commands["say"].make_context("say", say[2:]).params
    assert (params["text"], params["face_id"], params["as_is"]) == ("-1 degrees outside", "holly", False)
    push = shlex.split(push_line)
    params = commands["push"].make_context("push", push[2:]).params
    assert (str(params["audio"]), params["face_id"]) == ("-take.wav", "holly")


def test_the_viewer_s_backdrop_warning_keeps_a_scene_name_out_of_its_format_string() -> None:
    """A scene named with %c or %s is shown as text: console.warn's first argument is a constant."""
    source = (Path(__file__).resolve().parent.parent / "src" / "argus_mask" / "viewer" / "viewer.js").read_text(
        encoding="utf-8"
    )
    out = _node(f"""
const SCENE = '%c%s evil'; const ASKED_SCENE = null; const state = {{}};
const warned = []; console.warn = (...args) => warned.push(args);
{_function(source, "async function showScene(")}
await showScene(async () => {{ throw new Error('gone'); }});
console.log(JSON.stringify(warned[0]));
""")
    assert "%c" not in out[0] and out[1:] == ["%c%s evil", "gone"]


def test_a_stop_that_fails_says_so_and_leaves_stop_on() -> None:
    """A Stop the editor did not take is an error in the log, not silence: the broadcast may still be speaking, so
    Stop stays usable to try again and Send stays off."""
    source = (PAGE / "broadcast.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
let job = {{ id: 'j', kind: 'say', face: 'f', summary: 's', state: 'running', events: [] }};
const asked = [];
const json = async (url) => {{ asked.push(url); throw new Error('the editor does not answer'); }};
{_function(source, "function renderJob(")}
{_function(source, "async function stopJob(")}
renderJob();
await stopJob();
console.log(JSON.stringify({{ asked, state: job.state, buttons: ['send', 'stop'].map((b) => $(b).disabled),
  said: job.events.filter((e) => e.kind === 'error').map((e) => e.text) }}));
""")
    assert out == {
        "asked": ["/broadcast/j/stop"],
        "state": "running",
        "buttons": [True, False],
        "said": [
            "Stop did not take (the editor does not answer): the broadcast may still be playing. Press Stop again, "
            "or check the screens."
        ],
    }


def test_reach_maps_only_network_errors_to_unreachable() -> None:
    """Only browser network TypeErrors become the 'editor not running' message, preserving the original cause."""
    out = _node("""
const location = { host: '127.0.0.1:8111' };
async function caseOf(err) {
  globalThis.fetch = async () => { throw err; };
  try {
    await reach('/health');
    return { threw: false };
  } catch (caught) {
    return {
      threw: true,
      name: caught.name,
      isTypeError: caught instanceof TypeError,
      same: caught === err,
      message: caught.message,
      hasCause: caught.cause === err,
    };
  }
}
const net = await caseOf(new TypeError('Failed to fetch'));
const badUrl = await caseOf(new TypeError("Failed to execute 'fetch': Invalid URL"));
const policy = await caseOf(new Error('blocked by policy'));
const abort = await caseOf(Object.assign(new Error('aborted'), { name: 'AbortError' }));
console.log(JSON.stringify({ net, badUrl, policy, abort }));
""")
    assert "does not answer" in out["net"]["message"]
    assert "Failed to fetch" in out["net"]["message"]
    assert out["net"]["hasCause"] is True
    assert out["badUrl"]["same"] is True and out["badUrl"]["isTypeError"] is True
    assert "does not answer" not in out["badUrl"]["message"]
    assert out["policy"]["same"] is True and "does not answer" not in out["policy"]["message"]
    assert out["abort"]["same"] is True and out["abort"]["name"] == "AbortError"


def test_a_partial_lookalike_check_is_not_saved_silently() -> None:
    """Filling some look-alike fields used to drop the check on save with no message."""
    harness = _guided().replace("const status = () => {};", "let last = ''; const status = (msg) => { last = msg; };")
    out = _node(f"""
{harness}
const resultOf = () => null;
const checksList = () => el('div');
const scoresLine = () => el('div');
const stepShell = (_n, _s, body) => body;
record = {{ name: 'G', face: {{ save: {{ status: 'ready', blockers: [] }} }} }};
const posted = [];
const json = async (_url, opts) => {{ posted.push(JSON.parse(opts.body)); return {{}}; }};
const reload = async () => {{}};
{_function(GUIDED, "function savePanel(")}
const form = savePanel().at(-1);
form.all((n) => n.id === 'la-who')[0].value = 'the maintainer';
await form.onsubmit({{ preventDefault() {{}} }});
console.log(JSON.stringify({{ last, posted }}));
""")
    assert out["posted"] == []
    assert "incomplete" in out["last"] and "at" in out["last"]


def test_a_generated_candidate_does_not_reuse_a_name_still_in_the_set() -> None:
    """Removing candidate-1 used to make the next generate candidate-2 again, colliding with the one still listed."""
    source = (PAGE / "voices.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const clips = [
  {{ generated: true, name: 'candidate-1.wav', use: true }},
  {{ generated: true, name: 'candidate-2.wav', use: true }},
];
clips.splice(0, 1);
let state = {{ tts_url: 'http://tts' }};
$('gen-script').value = 'Hello there.';
$('gen-speaker').value = '1';
$('gen-desc').value = '';
$('gen-temp').value = '0.7';
const post = async () => ({{ state: 'done', id: 'j', seconds: 1, result: {{ sha: 's', transcript: 'Hello there.', report: {{}} }} }});
const json = async () => ({{}});
globalThis.fetch = async () => ({{ blob: async () => ({{}}) }});
const samplesOf = async () => [];
const paintClips = () => {{}};
const assessSet = async () => {{}};
{_function(source, "async function generate(")}
await generate();
console.log(JSON.stringify(clips.map((c) => c.name)));
""")
    assert out == ["candidate-2.wav", "candidate-1.wav"]


def test_a_generated_voice_is_kept_when_its_waveform_cannot_be_fetched() -> None:
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag) => document.createElement(tag);
const state = {{ tts_url: 'http://tts' }};
const clips = [];
const paintClips = () => {{}}; const assessSet = () => {{}};
const post = async () => ({{ id: 'j1', state: 'done', seconds: 3, result: {{ sha: 'abc', transcript: 'Hi.', report: {{}} }} }});
const samplesOf = async () => new Float32Array(1);
globalThis.fetch = async () => {{ throw new TypeError('Failed to fetch'); }};
const location = {{ host: 'editor' }};
{_function(VOICES, "async function generate(")}
$('gen-script').value = 'Hi.';
await generate();
console.log(JSON.stringify({{ names: clips.map((c) => c.name), note: $('gen-note').textContent }}));
""")
    assert out["names"] == ["candidate-1.wav"]
    assert "waveform did not load" in out["note"]


def test_backdrop_picker_refuses_save_when_read_fails_and_preserves_unlisted_scene() -> None:
    """A failed read of /scenes, /scenes/faces or /scenes/shots reports an error and blocks PUT; a saved scene not in
    /scenes gets a placeholder option so changing the shot does not clear it."""
    source = (PAGE / "faces.js").read_text(encoding="utf-8")
    out = _node(f"""
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const enc = encodeURIComponent;
const reviewSeq = 1;
const stage = {{ setShot() {{}}, setScene: async () => {{}} }};
const statuses = [];
const status = (msg, err = false) => statuses.push({{ msg, err }});
const puts = [];
let mode = 'fail_shots';
const json = async (url, opts) => {{
  if (opts?.method === 'PUT') {{ puts.push({{ url, body: JSON.parse(opts.body) }}); return {{}}; }}
  if (mode === 'fail_shots') {{
    if (url === '/scenes') return [{{ name: 'studio', title: 'Studio', built_in: true, cleared: true }}];
    if (url === '/scenes/faces') return {{ holly: 'studio' }};
    if (url === '/scenes/shots') throw new Error('503');
  }}
  if (mode === 'unlisted') {{
    if (url === '/scenes') return [{{ name: 'studio', title: 'Studio', built_in: true, cleared: true }}];
    if (url === '/scenes/faces') return {{ holly: 'retired-plate' }};
    if (url === '/scenes/shots') return {{ holly: 'close' }};
  }}
  return {{}};
}};
{_function(source, "async function backdropPicker(")}
const [, sel1, shot1] = await backdropPicker({{ id: 'holly' }}, 'export', 1, true);
sel1.value = 'studio';
sel1.onchange();
await tick();
const putsAfterFail = puts.length;
const errReported = statuses.some((s) => s.err);

mode = 'unlisted';
const [, sel2, shot2] = await backdropPicker({{ id: 'holly' }}, 'export', 1, true);
const hasPlaceholder = sel2.options.some((o) => o.value === 'retired-plate');
shot2.value = 'wide';
shot2.onchange();
await tick();
console.log(JSON.stringify({{ putsAfterFail, errReported, hasPlaceholder, lastPut: puts.at(-1) }}));
""")
    assert out["putsAfterFail"] == 0
    assert out["errReported"] is True
    assert out["hasPlaceholder"] is True
    assert out["lastPut"]["body"] == {"scene": "retired-plate", "shot": "wide"}


def test_voices_refresh_handles_missing_outstanding_field() -> None:
    """If /voice/state omits outstanding, refresh() still renders the voice list and Try picker."""
    source = (PAGE / "voices.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const store = {{ get() {{ return ''; }}, set() {{}} }};
const paintMake = () => {{}};
const verdictClass = () => '';
let state;
const statePayload = {{
  tts_url: 'http://tts', retries: true,
  voices: [{{ id: 'kept', name: 'Kept', delivery: 'live', source: {{ kind: 'own' }}, check: {{ verdict: 'good', speech_seconds: 1 }}, created: 0 }}],
}};
const json = async (url) => url === '/voices' ? {{ listed: true, voices: [] }} : statePayload;
{_function(source, "async function refresh(")}
await refresh();
console.log(JSON.stringify({{ options: [...$('try-voice').options].map((o) => o.value) }}));
""")
    assert out["options"] == ["kept"]


def test_voices_delete_awaits_refresh_and_catches_reload_error() -> None:
    """If refresh() rejects after DELETE succeeds, del.onclick must await and catch it instead of leaving an unhandled rejection."""
    source = (PAGE / "voices.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const store = {{ get() {{ return ''; }}, set() {{}} }};
const paintMake = () => {{}};
const verdictClass = () => '';
const confirm = () => true;
const alerts = [];
const alert = (msg) => alerts.push(msg);
let unhandled = 0;
process.on('unhandledRejection', () => {{ unhandled += 1; }});
let state;
let stateCalls = 0;
const statePayload = {{
  tts_url: 'http://tts', retries: true,
  voices: [{{ id: 'kept', name: 'Kept', delivery: 'live', source: {{ kind: 'own' }}, check: {{ verdict: 'good', speech_seconds: 1 }}, created: 0 }}],
}};
const json = async (url, opts) => {{
  if (opts?.method === 'DELETE') return {{}};
  if (url === '/voices') return {{ listed: true, voices: [] }};
  stateCalls += 1;
  if (stateCalls > 1) throw new Error('state down');
  return statePayload;
}};
{_function(source, "async function refresh(")}
await refresh();
const del = $('voices').all((n) => n.tagName === 'BUTTON' && n.textContent === 'Delete')[0];
await del.onclick();
await new Promise((r) => setTimeout(r, 0));
console.log(JSON.stringify({{ alerts, unhandled }}));
""")
    assert out == {"alerts": ["state down"], "unhandled": 0}


def test_voices_refresh_keeps_builtin_speaker_sharing_cloned_or_revoked_id() -> None:
    """Built-in service speakers without the clone: prefix must stay in Try even when a cloned or revoked voice shares their name."""
    source = (PAGE / "voices.js").read_text(encoding="utf-8")
    out = _node(f"""
const $ = (id) => document.getElementById(id);
const el = (tag, props = {{}}, ...children) => {{ const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; }};
const store = {{ get() {{ return ''; }}, set() {{}} }};
const paintMake = () => {{}};
const verdictClass = () => '';
let state;
const statePayload = {{
  tts_url: 'http://tts', retries: true,
  voices: [{{ id: 'alice', name: 'Alice', delivery: 'live', source: {{ kind: 'own' }}, check: {{ verdict: 'good', speech_seconds: 1 }}, created: 0 }}],
  outstanding: [{{ id: 'bob', tts: 'http://tts', reason: 'down' }}],
}};
const listed = [
  {{ name: 'alice', description: 'Built-in Alice' }},
  {{ name: 'bob', description: 'Built-in Bob' }},
  {{ name: 'clone:alice', description: 'Cloned Alice' }},
  {{ name: 'clone:bob', description: 'Revoked Bob' }},
  {{ name: 'clone:orphan', description: 'Orphan Clone' }},
];
const json = async (url) => url === '/voices' ? {{ listed: true, voices: listed }} : statePayload;
{_function(source, "async function refresh(")}
await refresh();
console.log(JSON.stringify({{
  options: [...$('try-voice').options].map((o) => [o.value, o.textContent]),
}}));
""")
    assert out["options"] == [
        ["alice", "Alice (live)"],
        ["alice", "Built-in Alice (service speaker)"],
        ["bob", "Built-in Bob (service speaker)"],
        ["clone:orphan", "Orphan Clone"],
    ]
