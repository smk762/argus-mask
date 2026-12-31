// Broadcast: pick a face, say something through TTS or play a file, and watch it go out.
// The editor runs the CLI's own `say` and `push` against the server; this page fills in their options.
// Everything the server sends is put on the page as text, never as HTML.

import { openScreen, screensText } from './screen.js';
import { still } from './thumbs.js';
import { $, api, el, json } from './reach.js';

const store = {
  get(key, fallback) { try { return JSON.parse(localStorage.getItem(`mask-broadcast.${key}`)) ?? fallback; } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem(`mask-broadcast.${key}`, JSON.stringify(value)); } catch { /* private window */ } },
};
const shell = (s) => (/^[\w@%+=:,./-]+$/.test(s) ? s : `'${String(s).replace(/'/g, "'\\''")}'`);

let state = { faces: [], screens: {}, live: [] };
// Saved faces links here with ?face=<id>: that face is chosen, and remembered like a click on it. The
// parameter is dropped from the address so a reload keeps whatever is picked after.
const asked = new URLSearchParams(location.search).get('face');
if (asked) { store.set('face', asked); history.replaceState(null, '', location.pathname); }
let face = asked || store.get('face', '');
const selectedFace = () => (state.server_ok && (state.faces || []).some((f) => f.id === face) ? face : '');
let job = null;   // the broadcast running from this page

// ---- faces -------------------------------------------------------------------------------------

function readiness(id) {
  if ((state.live || []).includes(id)) return { text: 'speaking', cls: 'live' };
  const screens = (state.screens || {})[id] || [];
  const s = screensText(screens);
  if (s.ready) return { text: `ready · ${screens.length} screen${screens.length === 1 ? '' : 's'}`, cls: 'ready' };
  return { text: s.text, cls: screens.length ? 'warn' : '' };
}

function renderFaces() {
  const box = $('faces');
  if (!state.server_ok) { box.replaceChildren(el('div', { className: 'empty', textContent: state.reason || 'The server is not answering.' })); return; }
  if (!state.faces.length) { box.replaceChildren(el('div', { className: 'empty', textContent: 'The server serves no faces. Export one from the editor.' })); return; }
  if (!state.faces.some((f) => f.id === face)) face = state.faces[0].id;
  box.replaceChildren(...state.faces.map((f) => {
    const r = readiness(f.id);
    const radio = el('input', { type: 'radio', name: 'face', value: f.id, checked: f.id === face });
    const onScreen = el('button', { type: 'button', className: 'small', textContent: 'On screen…' });
    onScreen.onclick = (e) => { e.stopPropagation(); openScreen(f.id, f.name); };
    const thumb = el('button', { type: 'button', className: 'thumb', textContent: '…', title: `Enlarge ${f.name}` });
    showStill(f, thumb);
    thumb.onclick = (e) => { e.preventDefault(); peek(f); };
    // An alias is not a face: it is removed on Saved faces.
    const del = el('button', { type: 'button', className: 'small danger', title: `Delete ${f.name}`, hidden: f.kind === 'alias' });
    del.setAttribute('aria-label', `Delete ${f.name}`);
    del.append(icon(BIN));
    const fav = el('button', { type: 'button', className: `small star${f.favourite ? ' on' : ''}`, hidden: f.kind === 'alias',
      title: f.favourite ? `Remove ${f.name} from favourites` : `Add ${f.name} to favourites` });
    fav.setAttribute('aria-label', `Favourite ${f.name}`);
    fav.setAttribute('aria-pressed', String(Boolean(f.favourite)));
    fav.append(icon(STAR, f.favourite));
    fav.onclick = (e) => { e.preventDefault(); e.stopPropagation(); star(f); };
    del.disabled = (state.live || []).includes(f.id);
    del.onclick = (e) => { e.preventDefault(); e.stopPropagation(); remove(f); };
    const row = el('label', { className: `face${f.id === face ? ' on' : ''}` },
      radio, thumb,
      el('span', { className: 'name', textContent: f.name }),
      el('span', { className: 'id', textContent: f.id }),
      el('span', { className: 'badges' },
        el('span', { className: `badge ${r.cls}`, textContent: r.text }),
        ...(f.cleared === false ? [el('span', { className: 'badge', textContent: 'personal', title: 'Your own screens only: not cleared to show or share' })] : []),
        el('span', { className: 'icons' }, fav, del)),
      el('span', { className: 'tools' }, onScreen));
    radio.onchange = () => choose(f.id);
    return row;
  }));
  updateTarget();
}

// Drawn, not emoji: a machine with no emoji font shows those as empty boxes.
function icon(shape, filled = false) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  for (const [k, v] of Object.entries({ viewBox: '0 0 16 16', width: 14, height: 14, fill: filled ? 'currentColor' : 'none', stroke: 'currentColor', 'stroke-width': 1.4, 'aria-hidden': 'true' })) svg.setAttribute(k, v);
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', shape);
  svg.append(path);
  return svg;
}

const BIN = 'M2 4h12M6 4V2h4v2M4 4l1 10h6l1-10M6.5 7v4M9.5 7v4';
const STAR = 'M8 1.5l2 4.2 4.5.6-3.3 3.1.8 4.5L8 11.7l-4 2.2.8-4.5L1.5 6.3l4.5-.6z';

async function star(f) {
  try {
    await json(`/favourites/${encodeURIComponent(f.id)}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on: !f.favourite }) });
  } catch (err) {
    window.alert(`${f.id} was not changed: ${err.message}`);
  }
  await refresh();
}

// Any face may be cleared from here, the editor's own or not: it goes to the trash, never away.
async function remove(f) {
  if (!window.confirm(`Delete ${f.name} (${f.id})? It moves to assets/.trash/; move it back to restore it.`)) return;
  try {
    await json(`/saved/${encodeURIComponent(f.id)}?from=export&any=1`, { method: 'DELETE' });
  } catch (err) {
    window.alert(`${f.id} was not deleted: ${err.message}`);
  }
  await refresh();
}

function choose(id) {
  face = id; store.set('face', face); renderFaces(); updateTarget();
  if (voicesFor !== null) selectVoice(wantedVoice());   // the voice this face last spoke with
  updateCli();
}

// ---- stills: a face's picture beside its name, enlarged on a click --------------------------------
// The list is redrawn on every refresh, so each still is asked for once and kept by face id while the face's
// `look` (its model and framing, from /broadcast/state) stays the same: a re-exported face is taken again.
// An alias shows the face it names. The editor keeps the picture (thumbs.js).

const stills = new Map();   // face id -> { look, url, error, ready: Promise }
function stillOf(f) {
  const id = f.kind === 'alias' && f.face ? f.face : f.id;
  const look = f.look ?? null;
  if (stills.get(id)?.look !== look) {
    const s = { look };
    s.ready = still(id, 'export').then((url) => { s.url = url; }, (err) => { s.error = err.message; });
    stills.set(id, s);
  }
  return stills.get(id);
}

function showStill(f, thumb) {
  const s = stillOf(f);
  const show = () => {
    if (s.url) thumb.replaceChildren(el('img', { src: s.url, alt: '' }));
    else if (s.error) { thumb.textContent = 'none'; thumb.title = `No picture: ${s.error}`; thumb.disabled = true; }
  };
  show();
  if (!s.url && !s.error) s.ready.then(show);
}

function peek(f) {
  const s = stillOf(f);
  if (!s.url) return;
  $('peek-img').src = s.url;
  $('peek-img').alt = f.name;
  $('peek-name').textContent = f.name;
  $('peek-pick').onclick = () => { $('peek').close(); choose(f.id); };
  $('peek').showModal();
}
$('peek-close').onclick = () => $('peek').close();
$('peek').onclick = (e) => { if (e.target === $('peek')) $('peek').close(); };   // a click outside the picture

function updateTarget() {
  const t = $('target');
  if (!face) { t.textContent = ''; return; }
  const name = state.faces.find((f) => f.id === face)?.name || face;
  const r = readiness(face);
  const warn = state.read_only ? 'The server is read-only: it will refuse to speak.'
    : state.driver && state.driver.available === false ? `The driver is down: ${state.driver.reason || 'no reason given'}.`
    : r.cls === 'live' ? `${name} is speaking now; a new broadcast waits its turn or is refused.`
    : r.cls === 'ready' ? '' : `${name}: ${r.text}. It will still speak, but no one may hear it.`;
  t.textContent = warn;
  t.className = 'warnline';
  $('send').textContent = `Speak as ${name}`;
  $('push-send').textContent = `Play as ${name}`;
}

async function refresh() {
  try { state = await json('/broadcast/state'); } catch (err) { state = { server_ok: false, reason: err.message, faces: [] }; }
  const s = $('server');
  s.className = state.server_ok ? 'ok' : 'bad';
  s.replaceChildren(el('b', { textContent: '● ' }), `Server ${state.server || ''}${state.server_ok ? '' : ': not answering'}${state.read_only ? ' (read-only)' : ''}`);
  if (!$('tts').value && state.tts_url) { $('tts').value = state.tts_url; loadVoices(); }
  const rec = state.record || { ok: false, reason: 'the editor did not say whether it can record' };
  $('record').disabled = !rec.ok;
  if (!rec.ok) $('record').checked = false;
  $('rec-hint').textContent = rec.ok ? `Saved in ${rec.dir}/, rendered once the broadcast ends.` : rec.reason;
  renderFaces();
  updateCli();
}

// ---- voices --------------------------------------------------------------------------------------

// Every configured TTS service's voices, one group each, then the service typed in the TTS URL field if it is
// not one of them, then voices typed before (kept in this browser, so a service that cannot list its speakers,
// like rag-chat's XTTS, still gets a pick list). A listed voice carries its service: choosing it sets the TTS
// URL to that service. Each face remembers the voice it last spoke with: choosing it chooses that voice again.

const OTHER = '\u0001other';
const AT = '\u0002';   // a listed voice's value: <tts url> AT <voice> [NUL <speaker>]
const RECENT_MAX = 16;
const faceVoice = (id) => (id ? store.get(`voice:${id}`, null) : null);
function wantedVoice() {
  return faceVoice(face) ?? (store.get('voice', '') || state.tts_voice || '');
}
function rememberVoice(value, typed) {
  store.set('voice', value);
  if (face) store.set(`voice:${face}`, value);
  if (typed && value) store.set('voices', [value, ...store.get('voices', []).filter((v) => v !== value)].slice(0, RECENT_MAX));
}
// A value as [its service, or '' for the TTS URL field's; the voice, with any speaker].
const splitValue = (v) => (v.includes(AT) ? [v.slice(0, v.indexOf(AT)), v.slice(v.indexOf(AT) + 1)] : ['', v]);
function selectVoice(want) {
  const select = $('voice');
  const values = [...select.options].map((o) => o.value).filter((v) => v !== OTHER);
  const tts = $('tts').value.trim();
  // A voice remembered by name alone (before voices carried their service) is found on this service, then any.
  const found = !want ? '' : values.includes(want) ? want
    : values.find((v) => v === `${tts}${AT}${want}`) ?? values.find((v) => splitValue(v)[1] === want);
  if (want && found === undefined) { select.value = OTHER; $('voice-other').value = splitValue(want)[1]; } else select.value = found;
  followVoice();
}
// The TTS URL follows the voice chosen: a listed voice is spoken by the service that listed it.
function followVoice() {
  const v = $('voice').value;
  $('voice-other-wrap').hidden = v !== OTHER;
  const [tts] = splitValue(v);
  if (tts && $('tts').value.trim() !== tts) $('tts').value = tts;
}

let voicesFor = null;
let configured = null;   // Promise of /voices/all's services, asked once
let typedService = null; // the TTS URL field's service when it is not a configured one
let services = [];       // the configured services, once asked
const host = (url) => { try { return new URL(url.replace(/^wyoming:/, 'http:')).host; } catch { return url; } };
const LOST_POLL_MS = 5000;   // asking after a broadcast whose polls stopped answering
const VOICES_RETRY_MS = 15000;
let voicesRetry = null;  // the one pending ask-again: each finished load replaces it
async function loadVoices(again = false) {
  const tts = $('tts').value.trim();
  if (tts === voicesFor) return;
  voicesFor = tts;
  configured ??= json('/voices/all').then((r) => r.services || [], () => []);
  // A service that is down or still loading may come with no voice list at all: read it as an empty one.
  const all = (await configured).map((s) => ({ ...s, voices: Array.isArray(s.voices) ? s.voices : [] }));
  // A service that could not list its voices this time (still loading, down) is asked again on the next call.
  if (!all.length || all.some((s) => s.reason)) configured = null;
  let typed = null;
  if (tts && !all.some((s) => s.tts_url === tts)) {
    typed = { tts_url: tts, engine: null, listed: false, voices: [] };
    try { Object.assign(typed, await json(`/voices?tts=${encodeURIComponent(tts)}`, { headers: { 'X-Argus-Mask': '1' } })); } catch (err) { typed.reason = err.message; }
    if (!Array.isArray(typed.voices)) typed.voices = [];
  }
  if (voicesFor !== tts) {
    if (!voicesRetry && (!services.length || services.some((s) => !s.voices.length)) && all.some((s) => !s.voices.length)) {
      voicesRetry = setTimeout(() => { voicesRetry = null; voicesFor = null; configured = null; loadVoices(true); }, VOICES_RETRY_MS);
    }
    return;   // the TTS changed while this list was asked for: the latest call fills the select
  }
  const kept = $('voice').value === OTHER ? $('voice-other').value.trim() : $('voice').value;
  services = all;
  typedService = typed;
  fillVoices();
  const count = services.reduce((n, s) => n + s.voices.length, 0) + (typed ? typed.voices.length : 0);
  $('voice').title = `${count} voices from ${services.length + (typed ? 1 : 0)} service(s)`;
  if (again === true) selectVoice(kept);   // a retry keeps what was picked or typed meanwhile (not an event: truthy)
  else {
    // A TTS URL typed by hand wins over the voice remembered on another service: that service's default instead.
    const want = wantedVoice();
    const wantTts = splitValue(want)[0];
    selectVoice(wantTts && wantTts !== tts ? '' : want);
  }
  updateCli();
  // A cold service (XTTS while its model loads) lists no voices yet: ask again until every one has some,
  // rather than leaving its group empty until a reload.
  clearTimeout(voicesRetry);
  voicesRetry = null;
  if ([...services, ...(typed ? [typed] : [])].some((s) => !s.voices.length)) {
    voicesRetry = setTimeout(() => { voicesRetry = null; voicesFor = null; configured = null; loadVoices(true); }, VOICES_RETRY_MS);
  }
}

function fillVoices() {
  const options = [el('option', { value: '', textContent: state.tts_voice ? `default (${state.tts_voice})` : "the service's default" })];
  const seen = new Set();
  for (const svc of [...services, ...(typedService ? [typedService] : [])]) {
    const label = `${svc.engine || 'TTS'} · ${host(svc.tts_url)}${svc.default ? ' · default' : ''}`;
    const group = el('optgroup', { label });
    for (const v of svc.voices || []) {
      const langs = v.languages && v.languages.length ? ` · ${v.languages.length > 3 ? `${v.languages.length} languages` : v.languages.join(', ')}` : '';
      const desc = v.description && v.description !== v.name ? ` (${v.description})` : '';
      group.append(el('option', { value: `${svc.tts_url}${AT}${v.name}`, textContent: `${v.name}${desc}${langs}` }));
      seen.add(v.name);
      for (const sp of v.speakers || []) group.append(el('option', { value: `${svc.tts_url}${AT}${v.name}\u0000${sp}`, textContent: `${v.name} · speaker ${sp}` }));
    }
    if (!svc.voices || !svc.voices.length) group.append(el('option', { disabled: true, textContent: svc.reason || 'no voices listed' }));
    options.push(group);
  }
  // The last voice typed before this list existed counts as used before too.
  const recent = [...new Set([...store.get('voices', []), store.get('voice', '')])]
    .filter((v) => v && !v.includes('\u0000') && !v.includes(AT) && !seen.has(v));
  if (recent.length) options.push(el('optgroup', { label: 'Used before' }, ...recent.map((v) => el('option', { value: v, textContent: v }))));
  options.push(el('option', { value: OTHER, textContent: 'other: type a name or speaker…' }));
  $('voice').replaceChildren(...options);
}

// The voice as the CLI's --voice takes it, and any speaker as a -p field (Wyoming's voice.speaker).
function chosenVoice() {
  const v = $('voice').value;
  if (v === OTHER) return { voice: $('voice-other').value.trim(), speaker: '' };
  const [voice, speaker = ''] = splitValue(v)[1].split('\u0000');
  return { voice, speaker };
}

// ---- extra fields --------------------------------------------------------------------------------

function paramRow(key = '', value = '') {
  const k = el('input', { type: 'text', placeholder: 'key', value: key });
  const v = el('input', { type: 'text', placeholder: 'value', value });
  const del = el('button', { type: 'button', className: 'small', textContent: '×', title: 'Remove' });
  const row = el('div', { className: 'row' }, k, v, del);
  del.onclick = () => { row.remove(); updateCli(); };
  for (const i of [k, v]) i.addEventListener('input', updateCli);
  $('params').append(row);
}
function params() {
  const out = {};
  for (const row of $('params').children) {
    const [k, v] = row.querySelectorAll('input');
    const key = k.value.trim();
    if (!key) continue;
    let value = v.value;
    try { const parsed = JSON.parse(value); if (['number', 'boolean'].includes(typeof parsed)) value = parsed; } catch { /* a string */ }
    out[key] = value;
  }
  const { speaker } = chosenVoice();
  if (speaker && !('speaker' in out)) out.speaker = speaker;
  // The slider, unless left to the service (or a temperature typed as an extra field already says)
  if (!$('temp-default').checked && !('temperature' in out)) out.temperature = Number($('temp').value);
  return out;
}

function paintTemperature() {
  $('temp-out').textContent = $('temp-default').checked ? '—' : Number($('temp').value).toFixed(2);
  $('temp').disabled = $('temp-default').checked;
}

// ---- the command line, kept equal to the form --------------------------------------------------------

function updateCli() {
  const text = $('text').value;
  $('count').textContent = `${text.length} / 5000`;
  const { voice } = chosenVoice();
  // The text and the file go last, after `--`: one starting with '-' ("-1 degrees") is then never read as an option.
  const parts = ['argus-mask say', '--face', shell(face || '<id>'), '--url', shell(state.server || 'http://127.0.0.1:8109')];
  const tts = $('tts').value.trim();
  if (tts && tts !== state.tts_url) parts.push('--tts-url', shell(tts));
  if (voice) parts.push('--voice', shell(voice));
  for (const [k, v] of Object.entries(params())) parts.push('-p', shell(`${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`));
  if (Number($('pause').value) !== 300) parts.push('--pause', String(Number($('pause').value) || 0));
  if (Number($('seed').value)) parts.push('--seed', String(Number($('seed').value)));
  if ($('stream').checked) parts.push('--stream');
  if (!$('tidy').checked) parts.push('--as-is');
  if ($('context').checked) parts.push('--context');
  parts.push('--', shell(text || '…'));
  $('cli').value = parts.join(' ');
  const file = $('file').files[0];
  $('push-cli').value = ['argus-mask push', '--face', shell(face || '<id>'), '--url', shell(state.server || 'http://127.0.0.1:8109'),
    ...(Number($('push-seed').value) ? ['--seed', String(Number($('push-seed').value))] : []), '--', shell(file ? file.name : '<file.wav>')].join(' ');
  store.set('form', { tts, pause: $('pause').value, seed: $('seed').value, stream: $('stream').checked, tidy: $('tidy').checked, context: $('context').checked,
    temp: $('temp').value, tempDefault: $('temp-default').checked });
}

// ---- sending, and what happens -------------------------------------------------------------------

// Record to file: its options, or null when not asked for (or not possible here).
function recording() {
  if (!$('record').checked || $('record').disabled) return null;
  return { size: $('rec-size').value, quality: $('rec-quality').value };
}

async function loadRecordings() {
  let clips = [];
  try { clips = await json('/recordings'); } catch { /* none to show */ }
  const box = $('recordings');
  if (!clips.length) { box.replaceChildren(); return; }
  box.replaceChildren(el('h3', { textContent: 'Recordings' }), ...clips.slice(0, 8).map((c) => {
    const href = api(`/recordings/${encodeURIComponent(c.name)}`);
    return el('div', {}, el('a', { href, target: '_blank', rel: 'noopener', textContent: c.name }),
      el('span', { textContent: `${(c.bytes / 1048576).toFixed(1)} MB · ${new Date(c.modified * 1000).toLocaleString()}` }));
  }));
}

function renderJob() {
  const log = $('log');
  if (!job) { log.replaceChildren(); return; }
  log.replaceChildren(
    el('div', { className: 'head', textContent: `${job.kind === 'say' ? 'Saying' : 'Playing'} as ${job.face}: ${job.summary} · ${job.state}` }),
    ...job.events.map((e) => el('div', { className: `ev ${e.kind}` }, el('span', { className: 'at', textContent: `${e.at.toFixed(1)}s` }), el('span', { textContent: e.kind === 'file' ? `recorded ${e.text}` : e.text }))),
    // The clip itself, once written: to watch here, or to keep.
    ...(job.files || []).map((name) => {
      const href = api(`/recordings/${encodeURIComponent(name)}`);
      return el('div', { className: 'clip' }, el('video', { src: href, controls: true, preload: 'metadata' }),
        el('a', { href, download: name, textContent: `Download ${name}` }));
    }),
  );
  // 'lost': the editor stopped answering polls, but the broadcast may still be speaking. Stop stays on and Send
  // off until a poll says how it ended.
  const running = job.state === 'running' || job.state === 'lost';
  for (const b of ['send', 'push-send']) $(b).disabled = running;
  for (const b of ['stop', 'push-stop']) $(b).disabled = !running || !job.id;   // no id: nothing to stop yet
}

async function follow(id, misses = 0) {
  try {
    job = await json(`/broadcast/${id}`);
  } catch (err) {
    // A 404 is the editor saying it has no such broadcast: it keeps them only while it runs, so it restarted
    // since, and no later poll will answer. Stop asking, and free Send.
    if (err.status === 404) {
      const text = `The editor no longer knows this broadcast (${err.message}): it restarted since. Check the screens.`;
      job = { ...(job || {}), state: 'gone', events: [...(job?.events || []), { at: 0, kind: 'error', text }] };
      renderJob();
      refresh();
      return;
    }
    // Any other failed poll says nothing about the broadcast, which runs on in the editor: keep following
    // (and Stop working) for a while before giving up on it.
    if (misses < 10) { setTimeout(() => follow(id, misses + 1), 1000); return; }
    // Still no answer: say so once, and go on asking, slower, until one says how the broadcast ended.
    if (job?.state !== 'lost') {
      job = { ...(job || {}), state: 'lost', events: [...(job?.events || []), { at: 0, kind: 'error', text: err.message }] };
    }
    renderJob();
    setTimeout(() => follow(id, misses + 1), LOST_POLL_MS);
    return;
  }
  renderJob();
  if (job.state === 'running') setTimeout(() => follow(id), 500);
  else { refresh(); loadRecordings(); }
}

async function start(request) {
  for (const b of ['send', 'push-send']) $(b).disabled = true;
  try {
    job = await request();
    renderJob();
    follow(job.id);
    refresh();
  } catch (err) {
    // An HTTP status is the editor refusing. No status is a lost reply: the broadcast may already be
    // speaking. Keep Send off until /broadcast/state says whether one is running.
    if (typeof err.status === 'number') {
      job = { kind: '', face, summary: '', state: 'refused', events: [{ at: 0, kind: 'error', text: err.message }] };
      renderJob();
      for (const b of ['send', 'push-send']) $(b).disabled = false;
      return;
    }
    const text = `The reply was lost (${err.message}): the broadcast may already be playing. Checking.`;
    job = { kind: '', face, summary: '', state: 'lost', events: [{ at: 0, kind: 'error', text }] };
    renderJob();
    await findStarted(text);
  }
}

// After a lost reply: ask /broadcast/state until it answers, then follow the broadcast that is running, or free
// Send when none is. The lost job has no id, so there is nothing to stop until then.
async function findStarted(text) {
  let state;
  try {
    state = await json('/broadcast/state');
  } catch {
    setTimeout(() => findStarted(text), LOST_POLL_MS);   // whether it started cannot be told yet
    return;
  }
  const running = (state.jobs || []).find((item) => item.state === 'running');
  if (running) {
    job = running;
    renderJob();
    follow(job.id);
    return;
  }
  job = { kind: '', face, summary: '', state: 'refused', events: [{ at: 0, kind: 'error', text: `${text} Nothing is playing.` }] };
  renderJob();
  for (const b of ['send', 'push-send']) $(b).disabled = false;
}

$('say').addEventListener('submit', (e) => {
  e.preventDefault();
  const target = selectedFace();
  if (!target) return;
  const { voice } = chosenVoice();
  const typed = $('voice').value === OTHER;
  rememberVoice(typed ? voice : $('voice').value, typed);
  if (typed) { fillVoices(); selectVoice(voice); }
  start(() => json('/broadcast/say', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ face: target, text: $('text').value, tts_url: $('tts').value.trim(), voice, params: params(),
      seed: Number($('seed').value) || 0, stream: $('stream').checked, tidy: $('tidy').checked, context: $('context').checked, pause: Number($('pause').value) || 0,
      ...(recording() ? { record: recording() } : {}) }),
  }));
});
$('push').addEventListener('submit', (e) => {
  e.preventDefault();
  const target = selectedFace();
  const file = $('file').files[0];
  if (!target || !file) return;
  const rec = recording();
  const also = rec ? `&record=1&record_size=${encodeURIComponent(rec.size)}&record_quality=${encodeURIComponent(rec.quality)}` : '';
  start(() => json(`/broadcast/push?face=${encodeURIComponent(target)}&seed=${Number($('push-seed').value) || 0}&name=${encodeURIComponent(file.name)}${also}`,
    { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: file }));
});
// A Stop that did not take says so in the log: the broadcast may still be speaking, and Stop stays on to try again.
async function stopJob() {
  if (!job) return;
  const { id } = job;
  try {
    await json(`/broadcast/${id}/stop`, { method: 'POST' });
  } catch (err) {
    if (job?.id !== id) return;   // another broadcast since: this one's failure is not news about it
    const text = `Stop did not take (${err.message}): the broadcast may still be playing. Press Stop again, or check the screens.`;
    job = { ...job, events: [...(job.events || []), { at: 0, kind: 'error', text }] };
    renderJob();
  }
}
for (const b of ['stop', 'push-stop']) $(b).onclick = stopJob;
for (const b of document.querySelectorAll('.tabs button')) {
  b.onclick = () => {
    for (const x of document.querySelectorAll('.tabs button')) x.classList.toggle('on', x === b);
    $('say').hidden = b.dataset.tab !== 'say';
    $('push').hidden = b.dataset.tab !== 'push';
  };
}
const copy = (input, button) => async () => {
  try { await navigator.clipboard.writeText($(input).value); } catch { $(input).select(); document.execCommand('copy'); }
  const was = $(button).textContent; $(button).textContent = 'Copied'; setTimeout(() => { $(button).textContent = was; }, 1200);
};
$('copy-cli').onclick = copy('cli', 'copy-cli');
$('copy-push-cli').onclick = copy('push-cli', 'copy-push-cli');
$('add-param').onclick = () => paramRow();
$('voice').addEventListener('change', () => {
  const v = $('voice').value;
  followVoice();
  if (v !== OTHER) rememberVoice(v, false);   // a pick from the list sticks to the face at once
  updateCli();
});
$('tts').addEventListener('change', () => loadVoices());   // not loadVoices itself: its event would read as a retry
for (const id of ['text', 'voice-other', 'pause', 'seed', 'stream', 'tidy', 'context', 'tts', 'file', 'push-seed']) $(id).addEventListener('input', updateCli);
for (const id of ['temp', 'temp-default']) $(id).addEventListener('input', () => { paintTemperature(); updateCli(); });
$('text').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !$('send').disabled) $('say').requestSubmit(); });

const savedRec = store.get('record', {});
if (savedRec.size) $('rec-size').value = savedRec.size;
if (savedRec.quality) $('rec-quality').value = savedRec.quality;
$('record').checked = Boolean(savedRec.on);
for (const id of ['record', 'rec-size', 'rec-quality']) {
  $(id).addEventListener('input', () => store.set('record', { on: $('record').checked, size: $('rec-size').value, quality: $('rec-quality').value }));
}
loadRecordings();
const saved = store.get('form', {});
if (saved.tts) $('tts').value = saved.tts;
if (saved.pause !== undefined) $('pause').value = saved.pause;
if (saved.seed !== undefined) $('seed').value = saved.seed;
$('stream').checked = Boolean(saved.stream);
$('tidy').checked = saved.tidy ?? true;
$('context').checked = Boolean(saved.context);
if (saved.temp !== undefined) $('temp').value = saved.temp;
if (saved.tempDefault !== undefined) $('temp-default').checked = saved.tempDefault;
paintTemperature();
await refresh();
await loadVoices();
// A broadcast already running from this editor (a reload mid-sentence): follow that one, not a
// finished job listed first. findStarted uses the same check after a lost reply.
const running = (state.jobs || []).find((j) => j.state === 'running');
if (running) { job = running; renderJob(); follow(job.id); }
setInterval(refresh, 3000);
