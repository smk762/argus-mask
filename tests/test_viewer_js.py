"""The viewer's JavaScript, where it can be held without a browser.

The clock is run in node (skipped where there is none) with a stub AudioContext and a stub page clock. The splat
head's clean-up needs a WebGL renderer, so its shape is checked in the source instead.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

VIEWER = Path(__file__).resolve().parent.parent / "src" / "argus_mask" / "viewer"


def _block(source: str, start: int) -> str:
    """The text from ``start`` to the close of the first brace block after it."""
    depth, i = 0, source.index("{", start)
    for j in range(i, len(source)):
        depth += {"{": 1, "}": -1}.get(source[j], 0)
        if depth == 0:
            return source[start : j + 1]
    raise AssertionError("no end")


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_timeline_runs_on_when_the_audio_context_is_suspended_and_resumed() -> None:
    """The audio clock and the page clock have unrelated origins: a switch between them carries the anchor across."""
    source = (VIEWER / "viewer.js").read_text(encoding="utf-8")
    functions = "\n".join(_block(source, source.index(f"function {n}(")) for n in ("clockNow", "timelineNow"))
    script = f"""
const page = {{ t: 1000 }};
const performance = {{ now: () => page.t * 1000 }};
let audio = {{ state: 'running', currentTime: 10 }};
let anchor = null;
let clockDomain = null;
{functions}
const out = [];
clockNow();
anchor = {{ clock: 10.25, t: 0 }};
audio.currentTime = 10.5; page.t = 1000.25; out.push(timelineNow());   // playing: 250 ms in
audio.state = 'suspended'; out.push(timelineNow());                    // suspended: the audio clock stands
page.t = 1001.25; out.push(timelineNow());                             // a second on the page's clock
audio.state = 'running'; out.push(timelineNow());                      // resumed: the audio clock again
audio.currentTime = 11; out.push(timelineNow());
console.log(JSON.stringify(out));
"""
    run = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
    times = json.loads(run.stdout)
    assert times == pytest.approx([250, 250, 1250, 1250, 1750], abs=1e-6), times


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_stream_s_label_stays_until_its_delayed_playout_is_over() -> None:
    """With external sound delayed (?delay=5000) the last words play seconds after 'end': the label stays for them."""
    source = (VIEWER / "viewer.js").read_text(encoding="utf-8")
    names = ("clockNow", "timelineNow", "clearStreamLabelAfter")
    functions = "\n".join(_block(source, source.index(f"function {n}(")) for n in names)
    script = f"""
const page = {{ t: 100 }};
const performance = {{ now: () => page.t * 1000 }};
let audio = null;
let anchor = null;
let clockDomain = null;
const LABEL_AFTER_MS = 4000;
const labels = {{ stream: 'Voice of a real person' }};
let shown = labels.stream;
const showDisclosure = () => {{ shown = labels.stream; }};
let labelTimer = null;
let timers = [];
const setTimeout = (fn, ms) => {{ timers.push({{ at: page.t + ms / 1000, fn }}); return timers.length; }};
const clearTimeout = () => {{ timers = []; }};
const advance = (s) => {{
  page.t += s;
  const due = timers.filter((t) => t.at <= page.t + 1e-9);
  timers = timers.filter((t) => t.at > page.t + 1e-9);
  due.forEach((t) => t.fn());
}};
{functions}
const out = [];
clockNow();
anchor = {{ clock: 100 + 0.25 + 5, t: 0 }};   // BUFFER_S 0.25 and DELAY_S 5: position 0 plays 5.25 s from now
page.t = 101;                                  // the stream's last frame (1000 ms) arrives and 'end' follows
clearStreamLabelAfter(1000);
advance(4); out.push(shown);                   // the old fixed 4 s: the last second has not played yet
advance(5.24); out.push(shown);                // 1000 ms played at 106.25; 4 s more is 110.25
advance(0.02); out.push(shown);
console.log(JSON.stringify(out));
"""
    run = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(run.stdout) == ["Voice of a real person", "Voice of a real person", None]
    end = _block(source, source.index("message.type === 'end'"))
    assert "clearStreamLabelAfter(Math.max(playoutEndMs, last ? last.t_ms : -Infinity))" in end
    assert "playoutEndMs = Math.max(playoutEndMs, startMs + (samples.length / sampleRate) * 1000)" in source


def test_a_splat_head_that_fails_to_come_up_is_disposed() -> None:
    """Past ``head.r = r`` the renderer holds a canvas, a context and a worker: a throw there disposes the head."""
    source = (VIEWER / "splat.js").read_text(encoding="utf-8")
    create = source[source.index("static async create(") : source.index("get canvas()")]
    after = create[create.index("head.r = r;") :]
    assert "try {" in after, "the work after the renderer is made is unguarded"
    guarded = after[after.index("try {") :]
    body = _block(guarded, 0)
    rest = guarded[len(body) :]
    assert "did not load in 60 s" in body
    assert rest.lstrip().startswith("catch (")
    handler = _block(rest, 0)
    assert handler.index("head.dispose()") < handler.index("throw ")


def _module(script: str) -> object:
    """Run ``script`` as a module in node, from the viewer's folder, with three.js's core as ``THREE``."""
    prelude = "const THREE = await import('./vendor/three.core.js');\n"
    run = subprocess.run(
        ["node", "--input-type=module", "-e", prelude + script],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        cwd=VIEWER,
    )
    return json.loads(run.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_backdrop_frees_its_quad() -> None:
    """Each scene switch disposes the backdrop: its full-screen quad's geometry goes with it."""
    out = _module("""
const { Backdrop } = await import('./backdrop.js');
const material = new THREE.ShaderMaterial({ uniforms: { uRes: { value: new THREE.Vector2() }, uTime: { value: 0 } } });
const b = new Backdrop(THREE, {}, 'ftl', { title: 'FTL' }, material, { maxPx: 960, maxFps: 60 });
const freed = [];
b.scene.traverse((node) => { if (node.isMesh) node.geometry.addEventListener('dispose', () => freed.push('geometry')); });
material.addEventListener('dispose', () => freed.push('material'));
b.dispose();
console.log(JSON.stringify(freed.sort()));
""")
    assert out == ["geometry", "material"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_rims_get_their_own_colour_back_for_no_backdrop_colour() -> None:
    """``Color.set`` never throws: a null or unreadable colour still restores the rims, never leans them to white."""
    source = (VIEWER / "look.js").read_text(encoding="utf-8")
    method = _block(source, source.index("  tintRims("))
    out = _module(f"""
const look = {{ rims: [{{ color: new THREE.Color(0x3355ff), userData: {{}} }}], {method} }};
const own = look.rims[0].color.getHexString();
const seen = [];
console.warn = () => {{}};
for (const c of ['#ff8800', null, '#ff8800', undefined, '#ff8800', 'no-such-colour']) {{
  look.tintRims(c);
  seen.push(look.rims[0].color.getHexString());
}}
console.log(JSON.stringify({{ own, seen }}));
""")
    own = out["own"]
    tinted, back = out["seen"][0], out["seen"][1::2]
    assert tinted != own
    assert out["seen"][::2] == [tinted] * 3
    assert back == [own] * 3


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_lip_budget_is_none_for_shapes_with_no_position_deltas() -> None:
    """A face listing jawOpen, mouthFunnel and mouthPucker with only normal deltas gets the jaw-only shaper."""
    out = _module("""
const { lipBudget } = await import('./motion.js');
const geo = new THREE.BufferGeometry();
geo.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(30), 3));
geo.morphAttributes.normal = [0, 1, 2].map(() => new THREE.Float32BufferAttribute(new Float32Array(30), 3));
const mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial());
mesh.morphTargetDictionary = { jawOpen: 0, mouthFunnel: 1, mouthPucker: 2 };
const root = new THREE.Group(); root.add(mesh);
console.log(JSON.stringify(lipBudget(root)));
""")
    assert out is None


def _splat_limits(calls: str) -> list:
    """Run the splat head's limit functions in node (they are plain arithmetic) and return what *calls* gives."""
    source = (VIEWER / "splat.js").read_text(encoding="utf-8")
    consts = "\n".join(
        line.removeprefix("export ")
        for line in source.splitlines()
        if line.startswith(("export const JAW =", "export const TURN =", "const TURN_KNEE ="))
    )
    functions = "\n".join(
        _block(source, source.index(f"export function {n}(")).removeprefix("export ")
        for n in ("eased", "turnLimit", "jawKnee")
    )
    script = f"{consts}\n{functions}\nconsole.log(JSON.stringify({calls}));"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_splat_head_never_turns_past_its_limits_and_eases_into_them() -> None:
    """A LAM head smears past what its portrait showed (#154): the turn is held inside the limits, with no kink."""
    yaws = _splat_limits("[0, 5, 12, 12.01, 20, 40, 90, -40].map((y) => turnLimit(null)({ yaw: y }).yaw)")
    assert yaws[:3] == [0, 5, 12]  # under the knee (0.6 of 20 degrees), a turn is shown as it is
    assert yaws[3] == pytest.approx(12.01, abs=1e-4)  # and just past it barely changes: slope 1 on both sides
    assert yaws[2] < yaws[4] < yaws[5] < yaws[6] < 20  # more turn always shows more, and never the limit
    assert yaws[7] == -yaws[5]
    # Tipped back (negative pitch) gives out sooner than tipped forward; the roll shows no new side.
    up, down, roll = _splat_limits(
        "(() => { const h = turnLimit(null); return [h({ pitch: -30 }).pitch, h({ pitch: 30 }).pitch, h({ roll: 30 }).roll]; })()"
    )
    assert -8 < up < -4.8 and 12 < down < 20 and roll == 30
    # A face's own limits replace the defaults one by one; switched off, the head turns as told.
    own = _splat_limits(
        "[turnLimit({ yaw: 12, pitch_up: null })({ yaw: 40, pitch: -30 }), turnLimit(null, true)({ yaw: 40, pitch: -30 })]"
    )
    assert own[0]["yaw"] < 12 and -8 < own[0]["pitch"] < -4.8
    assert own[1] == {"yaw": 40, "pitch": -30, "roll": 0}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_jaw_cap_sits_where_asked_then_where_the_face_says() -> None:
    knees = _splat_limits(
        "[jawKnee(null), jawKnee({ jaw: 0.5 }), jawKnee({ jaw: 0.5 }, 0.2), jawKnee({ jaw: null }), jawKnee(null, -1)]"
    )
    assert knees == [0.35, 0.5, 0.2, 0.35, 0]


def test_every_frame_a_splat_head_draws_ends_with_its_soft_edge() -> None:
    """The fade under the bust (#153) is drawn after the splats, live and in a recording alike, and reads no clock.

    Accessories (#67) may draw after the veil; the soft edge must still run every frame.
    """
    source = (VIEWER / "splat.js").read_text(encoding="utf-8")
    for method in ("step(t = 0)", "async exact(t = 0)"):
        body = _block(source, source.index(f"  {method} "))
        assert "this.veil();" in body, method
        at = body.index("this.veil();")
        assert at < body.index("this._drawAccessories();"), method
        assert body.rstrip("} \n").endswith("this._drawAccessories();"), method
        # Unconditional: in the method's own block (no if, loop or callback around it), and nothing returns first.
        opened = body[:at]
        assert opened.count("{") - opened.count("}") == 1, f"{method}: veil() is nested in a block"
        assert not re.search(r"\breturn\b", opened), f"{method}: a return before veil() can skip it"
        line = body[body.rfind("\n", 0, at) + 1 : body.find("\n", at)]
        assert line.strip() == "this.veil();", f"{method}: veil() shares its line with a condition: {line.strip()!r}"
    veil = _block(source, source.index("  veil() "))
    assert not any(word in veil for word in ("performance.now", "Date", "Math.random"))


def _splat_methods(*heads: str) -> str:
    """SplatHead's methods named by *heads* (``"async setScene("``), as an object literal to build a stand-in from."""
    source = (VIEWER / "splat.js").read_text(encoding="utf-8")
    out = []
    for head in heads:
        start = source.index(f"\n  {head}") + 3
        body = source.index(") {", start) + 2
        out.append(source[start:body] + _block(source, body))
    return "{\n" + ",\n".join(out) + "\n}"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_scene_that_loads_after_its_head_is_disposed_is_freed_not_attached() -> None:
    """A face switched while its backdrop loads: the backdrop that comes late is disposed, and the dead viewer untouched."""
    out = _module(f"""
let resolveMade; const freed = [];
const Backdrop = {{ create: () => new Promise((r) => {{ resolveMade = r; }}) }};
const SplatHead = {_splat_methods("async setScene(", "dispose(")};
const head = Object.assign(Object.create(SplatHead), {{
  r: {{ viewer: {{ renderer: {{}}, threeScene: {{ add: () => freed.push('attached') }} }}, dispose() {{}} }},
  aim() {{ freed.push('aimed'); }}, fit() {{ freed.push('fitted'); }}, shotFraming() {{}},
}});
const loading = head.setScene('ftl');
head.dispose();
resolveMade({{ texture: 't', dispose: () => freed.push('backdrop disposed') }});
const got = await loading;
console.log(JSON.stringify({{ got, freed, backdrop: head.backdrop ?? null }}));
""")
    assert out == {"got": None, "freed": ["backdrop disposed"], "backdrop": None}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_soft_edge_is_placed_again_when_the_canvas_is_resized() -> None:
    """The bust's shadow width comes from the camera's aspect: a resize (fit) drops the placed veil."""
    out = _module(f"""
const SplatHead = {_splat_methods("fit(")};
let size = [400, 300];
const renderer = {{ getSize: (v) => v.set(...size), setSize: (w, h) => {{ size = [w, h]; }} }};
const head = Object.assign(Object.create(SplatHead), {{
  r: {{ viewer: {{ renderer }} }}, host: {{ offsetWidth: 400, offsetHeight: 300 }}, veiled: 'close',
}});
head.fit(); const same = head.veiled;
head.host = {{ offsetWidth: 900, offsetHeight: 300 }};
head.fit();
console.log(JSON.stringify([same, head.veiled, size]));
""")
    assert out == ["close", None, [900, 300]]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_splat_framing_that_sets_only_distance_or_fov_keeps_the_head_s_height() -> None:
    """models.Framing's height defaults to 0, a mesh head's: a splat manifest that changes only the distance or the
    lens still aims at the head standing at about 1.65 m, not at the floor."""
    source = (VIEWER / "splat.js").read_text(encoding="utf-8")
    constants = source[source.index("export const SPLAT_FRAMING") : source.index("// Over a backdrop, closer")]
    framing = source[source.index("export function splatFraming(") : source.index("export const JAW")]
    script = (
        (constants + framing).replace("export ", "")
        + """
console.log(JSON.stringify([
  splatFraming({ distance: 1.0, height: 0, fov: 30 }),
  splatFraming({ distance: 0.6, height: 0, fov: 18 }),
  splatFraming({ distance: 1.2, height: 1.5, fov: 20 }),
]));
"""
    )
    run = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(run.stdout) == [
        {"distance": 1.0, "height": 1.65, "fov": 30},
        {"distance": 0.6, "height": 1.65, "fov": 18},
        {"distance": 1.2, "height": 1.5, "fov": 20},
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_splat_head_that_arrives_in_one_section_counts_as_built() -> None:
    """The renderer never clears its loading flag when its first build is also its last: about half of all loads from
    a local server waited out their 60 s with the head already drawn."""
    source = (VIEWER / "splat.js").read_text(encoding="utf-8")
    script = f"""
{_block(source, source.index("function splatBuilt("))}
const viewer = (over = {{}}, mesh = {{}}) => ({{
  isLoadingOrUnloading: () => true, splatRenderReady: true, runAfterNextSort: [],
  splatMesh: {{ finalBuild: true, getSplatCount: () => 20018, ...mesh }}, ...over,
}});
console.log(JSON.stringify([
  viewer(),                                    // built in one section, the flag stuck
  viewer({{}}, {{ finalBuild: false }}),           // only the first of several sections
  viewer({{ splatRenderReady: false }}),         // the last build is waiting for its sort
  viewer({{ runAfterNextSort: [() => {{}}] }}),    // as above, drawn meanwhile
  viewer({{}}, {{ getSplatCount: () => 0 }}),
  viewer({{ splatMesh: null }}),
].map(splatBuilt)));
"""
    run = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(run.stdout) == [True, False, False, False, False, False]
