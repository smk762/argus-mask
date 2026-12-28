// Bombadil properties of the hosted demo (#291): it clicks, types, scrolls and reloads its way round demo/out at
// random and checks every property below in each state it reaches. CI runs it on every PR (ci.yml, job `bombadil`).
// Locally: `npm ci && ./run.sh` in this folder (run.sh says what it needs).
//
// An extractor runs inside the page, so it is self-contained and returns JSON. The media and dialog states settle
// through queued events, so a property of them fails only if it is still broken a moment later.

import { always, eventually, now } from "@antithesishq/bombadil";
import { isAction } from "@antithesishq/bombadil/actions";
import { actions, type ActionTemplate, extract, registerCustomAction, weighted } from "@antithesishq/bombadil/browser";
import { defaultActions } from "@antithesishq/bombadil/browser/defaults";
import { clicks } from "@antithesishq/bombadil/browser/defaults/actions";

export {
  noConsoleErrors,
  noHttpErrorCodes,
  noUncaughtExceptions,
  noUnhandledPromiseRejections,
} from "@antithesishq/bombadil/browser/defaults/properties";

const page = extract((state) => {
  const doc = state.document;
  const audio = doc.querySelector<HTMLAudioElement>("#audio");
  const play = doc.querySelector("#play");
  const scrub = doc.querySelector<HTMLInputElement>("#scrub");
  const caption = doc.querySelector("#caption");
  const dialog = doc.querySelector<HTMLDialogElement>("#credits");
  const current = Array.from(doc.querySelectorAll("#transcript .line.on")).map((b) => b.textContent ?? "");
  const clips = Array.from(doc.querySelectorAll("#clips button"));
  return {
    onDemo: play !== null,
    loading: (doc.querySelector("#status")?.textContent ?? "").startsWith("Loading"),
    lines: Array.from(doc.querySelectorAll("#transcript .line")).map((b) => b.textContent ?? ""),
    playPressed: play ? play.getAttribute("aria-pressed") : null,
    playLabel: play ? (play.querySelector(".label")?.textContent ?? "") : null,
    playing: audio ? !audio.paused : false,
    clips: clips.length,
    clip: clips.find((b) => b.getAttribute("aria-pressed") === "true")?.textContent ?? null,
    clipsPressed: clips.filter((b) => b.getAttribute("aria-pressed") === "true").length,
    current,
    caption: caption ? (caption.textContent ?? "") : "",
    scrub: scrub ? { min: Number(scrub.min), max: Number(scrub.max), value: Number(scrub.value) } : null,
    creditsOpen: dialog ? dialog.open : false,
    focusInCredits: dialog ? dialog.contains(doc.activeElement) : false,
    focusOn: doc.activeElement ? doc.activeElement.tagName : null,
  };
});

// #play is a toggle: pressed, and labelled Pause, exactly while the audio plays.
const playInStep = () => {
  const p = page.current;
  return p.playPressed === null || (p.playPressed === String(p.playing) && p.playLabel === (p.playing ? "Pause" : "Play"));
};
// The window is several LOOK_AGAIN_MS long: a property is only checked in the states Bombadil samples, and a runner
// drawing in software can hold the page for seconds (a resize), with the audio's events still queued behind it.
const LOOK_AGAIN_MS = 500;
export const playButtonFollowsTheAudio = always(
  now(() => !playInStep()).implies(eventually(playInStep).within(5, "seconds")),
);

// One clip is chosen, from the moment the list is drawn.
export const exactlyOneClipIsPressed = always(() => page.current.clips === 0 || page.current.clipsPressed === 1);

// The caption over the face and the transcript say the same thing: one line at most is current, and the caption is
// that line or empty. The caption and the transcript's highlight are set in separate steps of a time update, so a
// disagreement fails only if it is still there a few looks later, as the play button's does.
export const atMostOneLineIsCurrent = always(() => page.current.current.length <= 1);
const captionMatches = () => page.current.caption === (page.current.current[0] ?? "");
export const captionIsTheCurrentLine = always(
  now(() => !captionMatches()).implies(eventually(captionMatches).within(5, "seconds")),
);

// The browser clamps the value into min..max, so this catches a NaN or a range turned inside out.
export const scrubberStaysInRange = always(() => {
  const s = page.current.scrub;
  return s === null || (s.max >= s.min && s.value >= s.min && s.value <= s.max);
});

// A modal dialog: nothing in the page behind it takes the focus. BODY is nothing focused: Tab past the last button
// stops once on the browser's own controls, and comes back into the dialog.
export const focusStaysInTheCreditsDialog = always(() => {
  const p = page.current;
  return !p.creditsOpen || p.focusInCredits || p.focusOn === "BODY";
});

// Left to itself the walk follows links, and spends most of a run in the docs with nothing playing: the properties
// above would pass without being tried. So from the docs it heads back to the demo, gives a clip time to load and to
// play (Bombadil's own Wait is about 50 ms), and favours the player's own buttons.
//
// A CI runner has no GPU, and a splat head does not come up in Chrome's software renderer: its clips say "Loading…"
// for a minute and then that they did not load. build.sh therefore lists the mesh clip first, so every visit starts
// on one that plays; the splat clips are still clicked, as a clip that is slow or fails.
const linger = registerCustomAction("linger", async (doc, _window, ms: number) => {
  const end = Date.now() + ms;
  const loading = () => (doc.querySelector("#status")?.textContent ?? "").startsWith("Loading");
  const wasLoading = loading();
  while (Date.now() < end && (!wasLoading || loading())) await new Promise((done) => setTimeout(done, 50));
});
const MESH_CLIP = "How it works";
const clickOn = (wanted: (text: string) => boolean) =>
  clicks.filter((a: ActionTemplate) => isAction(a, "Click") && wanted((a.Click.fingerprint.textContent ?? "").trim()));
const player = clickOn((text) => text === "Play" || text === "Pause" || page.current.lines.includes(text));
const meshClip = clickOn((text) => text === MESH_CLIP);
const home = clickOn((text) => text === "Demo");
const credits = clickOn((text) => text === "Credits");
const tab = actions(() => [{ PressKey: { code: 9 } }]);

// An occasional resize between a phone and a desktop.
const resize = actions(() => [{ SetViewport: { width: [360, 1280], height: [640, 900] } }]);
export const demoActions = weighted([
  [30, defaultActions],
  [5, resize],
  // Out of step: do nothing but look again until the property's window is out, or the next click may put the button
  // right and hide it.
  [5000, actions(() => [linger(LOOK_AGAIN_MS)]).when(() => !playInStep())],
  [60, actions(() => [linger(4000)]).when(() => page.current.onDemo && page.current.loading)],
  [30, actions(() => [linger(700)]).when(() => page.current.playing)],
  [50, player.when(() => page.current.onDemo && !page.current.loading && !page.current.creditsOpen)],
  [90, meshClip.when(() => page.current.loading && page.current.clip !== MESH_CLIP && !page.current.creditsOpen)],
  [12, credits.when(() => page.current.onDemo && !page.current.creditsOpen)],
  [40, tab.when(() => page.current.creditsOpen)],
  [60, home.when(() => !page.current.onDemo)],
]);
