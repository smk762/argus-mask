// Saved faces: every face in the assets root and every preview, to review, remix, rename or delete.
// Rename and delete touch only faces the editor made; the server says so if not.
// Everything the server sends is put on the page as text, never as HTML.

import { Stage, modelUrl, restSets } from './stage.js';
import { openScreen, screensText } from './screen.js';
import { still } from './thumbs.js';
import { json } from './reach.js';

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};

function status(text, bad = false) {
  $('status').textContent = text;
  $('status').classList.toggle('bad', bad);
}


const enc = encodeURIComponent;
const when = (t) => new Date(t * 1000).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const mb = (b) => `${(b / 1048576).toFixed(1)} MB`;
// The copy a card stands for: the export (what screens get) if there is one, else the preview.
const main = (row) => (row.export ? 'export' : 'preview');

// ---- thumbnails (thumbs.js) ---------------------------------------------------------------

function thumbnail(row, img, wait) {
  still(row.id, main(row)).then(
    (url) => { img.src = url; wait.remove(); },
    (err) => { wait.textContent = 'no preview'; wait.title = err.message; },
  );
}

// ---- the grid ----------------------------------------------------------------------------------

let rows = [];
function render() {
  const filter = $('filter').value.trim().toLowerCase();
  const grid = $('grid');
  grid.replaceChildren();
  const shown = rows.filter((r) => {
    const name = (r.export || r.preview || {}).name || '';
    return !filter || r.id.includes(filter) || name.toLowerCase().includes(filter);
  });
  $('empty').hidden = rows.length > 0;
  for (const row of shown) grid.append(card(row));
}

function card(row) {
  const copy = row[main(row)];
  const img = el('img', { alt: '' });
  const wait = el('div', { className: 'wait', textContent: row.refused ? 'not served' : 'rendering…' });
  const shot = el('div', { className: 'shot', title: 'Review' }, img, wait);
  const badges = el('div', { className: 'badges' });
  if (row.export) badges.append(el('span', { className: 'badge live', textContent: 'on /faces', title: `assets/${row.id}` }));
  // A preview the same as the export (just exported) is not worth a word; a different one is.
  if (row.preview && !row.export) badges.append(el('span', { className: 'badge preview', textContent: 'preview only', title: `assets/.preview/${row.id}` }));
  if (row.preview && row.export && row.preview.sha256 !== row.export.sha256) {
    badges.append(el('span', { className: 'badge preview', textContent: 'unexported changes', title: `assets/.preview/${row.id} differs from the export` }));
  }
  if (copy) {
    badges.append(el('span', { className: 'badge', textContent: copy.kind, title: copy.cleared ? 'Cleared to show or share' : 'Personal use: not cleared to show or share' }));
    if (copy.license) badges.append(el('span', { className: 'badge', textContent: copy.license }));
  }
  for (const [name, face] of Object.entries(aliases)) {
    if (face === row.id) badges.append(el('span', { className: 'badge alias', textContent: `as ${name}`, title: `The alias ${name} points here` }));
  }
  const info = el('div', { className: 'info' },
    el('div', { className: 'name', textContent: copy ? copy.name : row.id }),
    el('div', { className: 'id', textContent: row.id }),
    badges,
  );
  if (copy) info.append(el('div', { className: 'meta', textContent: `${when(copy.updated)} · ${mb(copy.bytes)}` }));
  if (row.refused) info.append(el('div', { className: 'refused', textContent: `Not served: ${row.refused}` }));
  if (row.export && !row.refused) {  // served: say who is watching it, kept current by watchScreens()
    const line = el('div', { className: 'meta screens' });
    line.dataset.face = row.id;
    info.append(line);
  }

  const editable = [row.export, row.preview].some((c) => c && c.editable);
  const notMine = 'Only faces the editor made can be changed here.';
  const review = el('button', { type: 'button', textContent: 'Review', disabled: !copy });
  const remix = el('button', { type: 'button', textContent: 'Remix', disabled: !editable, title: editable ? 'Open its preset in the editor, under a new id' : 'No preset: it was not made by the editor.' });
  // Rename moves every copy together, so it needs them all to be the editor's; delete can take one alone.
  const renamable = editable && [row.export, row.preview].every((c) => !c || c.editable);
  const rename = el('button', { type: 'button', textContent: 'Rename', disabled: !renamable, title: renamable ? '' : notMine });
  const del = el('button', { type: 'button', className: 'danger', textContent: 'Delete', disabled: !editable, title: editable ? 'Move to assets/.trash/' : notMine });
  review.onclick = () => openReview(row);
  shot.onclick = () => copy && openReview(row);
  remix.onclick = () => { location.href = `./?remix=${enc(row.id)}&from=${row.export?.editable ? 'export' : 'preview'}`; };
  rename.onclick = () => openRename(row);
  del.onclick = () => remove(row);

  if (copy) thumbnail(row, img, wait);
  const onScreen = el('button', { type: 'button', textContent: 'On screen…', disabled: !row.export || Boolean(row.refused),
    title: row.export ? 'Open it on a screen, and check it is ready to speak' : 'Only an exported face is served' });
  onScreen.onclick = () => openScreen(row.id, copy ? copy.name : row.id);
  const broadcast = el('button', { type: 'button', textContent: 'Broadcast…', disabled: !row.export || Boolean(row.refused),
    title: row.export ? 'Say something through it, or play a file into it' : 'Only an exported face is served' });
  broadcast.onclick = () => { location.href = `./broadcast.html?face=${enc(row.id)}`; };
  return el('div', { className: 'card' }, shot, info, el('div', { className: 'actions' }, review, onScreen, broadcast, remix, rename, del));
}

// ---- aliases: stable names (a persona's "holly") pointing at a face ----------------------------

let aliases = {};
function renderAliases() {
  const served = rows.filter((r) => r.export && !r.refused).map((r) => r.id);
  const options = (chosen) => served.map((id) => el('option', { value: id, textContent: id, selected: id === chosen }));
  const prev = $('alias-face').value;
  $('alias-face').replaceChildren(...options(served.includes(prev) ? prev : served[0]));
  $('alias-list').replaceChildren(...Object.entries(aliases).map(([name, face]) => {
    // A face that is not served (refused, preview only, deleted) has no option: show it anyway, so the row
    // tells the truth and choosing any served face is a change.
    const pick = el('select', {}, ...(served.includes(face) ? [] : [el('option', { value: face, textContent: `${face} (not served)`, selected: true, disabled: true })]), ...options(face));
    pick.onchange = () => setAlias(name, pick.value);
    const screen = el('button', { type: 'button', textContent: 'On screen…', title: `A link that asks for ${name}, whatever it points at` });
    screen.onclick = () => openScreen(name, `${name} (now ${face})`);
    const drop = el('button', { type: 'button', className: 'danger', textContent: 'Remove' });
    drop.onclick = async () => {
      if (!window.confirm(`Remove the alias ${name}? Screens and sources that ask for ${name} will find no face.`)) return;
      try { await json(`/aliases/${enc(name)}`, { method: 'DELETE' }); await load(); status(`Removed ${name}.`); } catch (err) { status(err.message, true); }
    };
    return el('div', { className: 'alias-row' }, el('b', { textContent: name }), el('span', { textContent: '→' }), pick, screen, drop);
  }));
  if (!Object.keys(aliases).length) $('alias-list').append(el('div', { className: 'meta', textContent: 'None yet.' }));
}
async function setAlias(name, face) {
  try {
    await json(`/aliases/${enc(name)}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ face }) });
    await load();
    status(`${name} now points at ${face}.`);
    return true;
  } catch (err) {
    // Reload first: load() ends by saying how many faces there are, which would replace the reason.
    let why = err.message;
    try { await load(); } catch (reload) { why += ` (and the list did not reload: ${reload.message})`; }
    status(why, true);
    return false;
  }
}
$('alias-new').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (await setAlias($('alias-name').value.trim(), $('alias-face').value)) $('alias-name').value = '';  // kept to fix on a refusal
});

async function load() {
  rows = await json('/saved');
  try { ({ aliases } = await json('/aliases')); } catch { aliases = {}; }
  renderAliases();
  render();
  status(`${rows.length} face${rows.length === 1 ? '' : 's'}.`);
  watchScreens();
}

// Which exported faces a screen is watching, and whether it will be heard: every few seconds.
let screensTimer = null;
async function watchScreens() {
  clearTimeout(screensTimer);
  let reply = null;
  try { reply = await json('/screens'); } catch { /* the editor itself went away */ }
  try {
    for (const line of document.querySelectorAll('.screens')) {
      if (!reply || !reply.server_ok) { line.textContent = 'Server not answering'; line.className = 'meta screens'; continue; }
      const t = screensText((reply.screens || {})[line.dataset.face]);
      line.textContent = t.text;
      line.className = `meta screens${t.ready ? ' ready' : ''}`;
    }
  } finally {   // one odd reply must not end the watching
    clearTimeout(screensTimer);   // again: a load() during the await started its own round
    screensTimer = setTimeout(watchScreens, 4000);
  }
}

// ---- review --------------------------------------------------------------------------------

const stage = new Stage();
// Reviews may overlap (a quick switch of copy or framing, another face): after each wait, only the latest one goes
// on, so the stage, the buttons and the side panel are all for one face. A click takes the stage (reviewSeq) only
// once its manifest is here: one that is refused leaves the review in progress to finish, or the stage would show
// that review's model under the name, buttons and pickers of the one before.
let reviewClicks = 0;
let reviewSeq = 0;
async function openReview(row, place = main(row), framing = 'head') {
  const token = ++reviewClicks;
  const manifest = await json(`/face/${enc(row.id)}?from=${place}`).catch((err) => { status(err.message, true); return null; });
  if (!manifest || token < reviewSeq) return;   // refused, or a later click (or a close) got there first
  reviewSeq = token;
  $('modal').hidden = false;
  stage.attach($('stage'));
  const framed = framing !== 'head' && manifest.framings?.[framing];
  const shown = framed || { model: manifest.model, framing: manifest.framing };
  try {
    await stage.load(modelUrl(row.id, manifest, `from=${place}&v=${shown.model.sha256}`, framed ? framing : 'head'),
      shown.framing || {}, manifest.model.format, { body: framed ? framing : null, limits: manifest.limits });
  } catch (err) {
    if (token !== reviewSeq) return;
    // Its model did not load: nothing of the face before may stay to be clicked (a rest set or backdrop saved to it).
    $('m-name').textContent = `${row.id}: did not load`;
    for (const id of ['m-which', 'm-poses', 'm-side']) $(id).replaceChildren();
    status(err.message, true);
    return;
  }
  if (token !== reviewSeq) return;
  // An exported face keeps the rest set picked here (expressions.json); a preview's only previews.
  const keep = place === 'export' ? async (name) => {
    try {
      await json(`/expressions/faces/${enc(row.id)}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ set: name }) });
      restSets(true);
      status(`${row.id} rests ${name} on screens from their next load.`);
    } catch (err) { status(err.message, true); }
  } : null;
  stage.poseButtons($('m-poses'), [], { faceId: row.id, onRest: keep });
  $('m-name').textContent = `${manifest.name} (${manifest.id})`;
  const which = $('m-which');
  which.replaceChildren();
  if (row.export && row.preview) {
    for (const p of ['export', 'preview']) {
      const b = el('button', { type: 'button', textContent: p === 'export' ? 'exported' : 'preview', className: p === place ? 'on' : '' });
      b.onclick = () => openReview(row, p, framing);
      which.append(b);
    }
  }
  // The framings this copy has (#62): the head, and the waist up and full body if they were built.
  for (const f of ['head', ...Object.keys(manifest.framings || {})].filter((f, _, all) => all.length > 1)) {
    const b = el('button', { type: 'button', textContent: { head: 'head', waist: 'waist up', full: 'full body' }[f] || f, className: f === (framed ? framing : 'head') ? 'on' : '' });
    b.onclick = () => openReview(row, place, f);
    which.append(b);
  }
  const prov = manifest.provenance;
  const backdrop = await backdropPicker(row, place, token, manifest.model.format === 'lam-splat');
  if (!backdrop) return;
  $('m-side').replaceChildren(
    el('h2', { textContent: 'Where' }), el('p', { textContent: place === 'export' ? `assets/${row.id}: on the server's /faces` : `assets/.preview/${row.id}: the editor's preview` }),
    ...backdrop,
    el('h2', { textContent: 'Licence' }), el('p', { textContent: prov.license || '—' }),
    el('h2', { textContent: 'Kind' }), el('p', { textContent: prov.cleared ? prov.kind : `${prov.kind}: your own screens only, not cleared to show or share` }),
    ...(prov.release_sha256 ? [el('h2', { textContent: 'Release' }), el('p', { textContent: `${prov.subject || 'subject not named'}, release sha256 ${prov.release_sha256}` })] : []),
    el('h2', { textContent: 'Source' }), el('p', { textContent: prov.source }),
    el('h2', { textContent: 'Credits and notes' }), el('p', { textContent: prov.notes || '—' }),
    el('h2', { textContent: 'Model' }), el('p', { textContent: `${manifest.model.file}${manifest.model.format === 'lam-splat' ? ' (LAM splat head)' : ''}, ${manifest.blendshapes.length} of 52 shapes\nsha256 ${manifest.model.sha256}` }),
  );
  $('m-close').focus();
}
// The backdrop a face shows on screens that do not ask for one (scenes.json), previewed on the stage. An exported
// face keeps the choice; a preview only previews, as for rest sets.
async function backdropPicker(row, place, token, splatHead) {
  const failed = [];
  const load = (path, fallback) => json(path).catch((err) => {
    failed.push(`${path} (${err?.message || err})`);
    return fallback;
  });
  const [scenes, chosen, shots] = await Promise.all([
    load('/scenes', []), load('/scenes/faces', {}), load('/scenes/shots', {}),
  ]);
  if (token !== reviewSeq) return null;   // a later review has the stage
  const readFailed = failed.length > 0;
  if (readFailed) status(`Saved backdrop/shot could not be read (${failed.join(', ')}): previewing only until reloaded.`, true);
  const current = place === 'export' ? chosen[row.id] || '' : '';
  // A splat head's shot, chosen with the backdrop: some want the head close, some a floating head with room around.
  const shot = el('select', { id: 'm-shot', ariaLabel: 'Shot' },
    el('option', { value: '', textContent: 'Shot: as the background suits (close over a scene, wide on plain)' }),
    el('option', { value: 'close', textContent: 'Shot: close, head and shoulders' }),
    el('option', { value: 'wide', textContent: 'Shot: wide, a floating head with room around it' }));
  shot.value = place === 'export' ? shots[row.id] || '' : '';
  shot.hidden = !splatHead;
  stage.setShot(shot.value);
  const sceneOptions = scenes.map((s) => el('option', {
    value: s.name,
    textContent: `${s.title} (${s.name}${s.built_in ? '' : ', yours'})${s.cleared ? '' : ': your own screens only'}`,
  }));
  if (current && !scenes.some((s) => s.name === current)) {
    sceneOptions.unshift(el('option', { value: current, textContent: `${current} (saved, not listed)` }));
  }
  const select = el('select', { id: 'm-scene', ariaLabel: 'Backdrop' },
    el('option', { value: '', textContent: 'None: a plain background' }),
    ...sceneOptions);
  select.value = current;
  const show = (name) => stage.setScene(name).catch((err) => status(`The backdrop could not be shown: ${err.message}`, true));
  show(current);
  const save = async () => {
    if (place !== 'export') { status('Previewing only: export the face to keep a backdrop.'); return; }
    if (readFailed) { status('Previewing only: saved backdrop/shot could not be read; reopen to save.', true); return; }
    try {
      const body = { scene: select.value || null, shot: splatHead ? shot.value || null : null };
      await json(`/scenes/faces/${enc(row.id)}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const framed = splatHead && shot.value ? `, ${shot.value}` : '';
      status(`${row.id} shows ${select.value || 'a plain background'}${framed} on screens from their next load (a screen's own ?scene= and ?shot= win).`);
    } catch (err) { status(err.message, true); }
  };
  select.onchange = () => { show(select.value); save(); };
  shot.onchange = () => { stage.setShot(shot.value); save(); };
  return [el('h2', { textContent: 'Backdrop' }), select, shot];
}

function closeReview() { reviewSeq = ++reviewClicks; $('modal').hidden = true; }   // a review still loading must not reopen it
$('m-close').onclick = closeReview;
window.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('modal').hidden) closeReview(); });

// ---- rename and delete -----------------------------------------------------------------------

let renaming = null;
function openRename(row) {
  renaming = row;
  const copy = row[main(row)];
  $('r-name').value = copy.name;
  $('r-id').value = row.id;
  $('r-err').textContent = '';
  $('rename').showModal();
  $('r-name').select();
}
$('r-cancel').onclick = () => $('rename').close();
$('rename-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const row = renaming;
  const copy = row[main(row)];
  const change = {};
  const name = $('r-name').value.trim();
  const id = $('r-id').value.trim();
  if (name && name !== copy.name) change.name = name;
  if (id && id !== row.id) change.id = id;
  if (!Object.keys(change).length) { $('rename').close(); return; }
  try {
    const done = await json(`/saved/${enc(row.id)}/rename`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(change) });
    $('rename').close();
    await load();
    status(change.id ? `Renamed ${row.id} to ${done.id}. Screens that asked for ${row.id} need the new id.` : `Renamed ${row.id}.`);
  } catch (err) {
    $('r-err').textContent = err.message;
  }
});

async function remove(row) {
  const what = [row.export?.editable && `assets/${row.id}`, row.preview?.editable && `the preview`].filter(Boolean).join(' and ');
  if (!window.confirm(`Delete ${row.id}? This moves ${what} to assets/.trash/; move it back to restore it.`)) return;
  try {
    // Only the copies the editor made: a preview over someone else's export goes alone.
    const only = row.export?.editable && row.preview?.editable ? '' : row.export?.editable ? '?from=export' : '?from=preview';
    const done = await json(`/saved/${enc(row.id)}${only}`, { method: 'DELETE' });
    await load();
    status(`Deleted ${row.id}: it is in ${done.trash}.`);
  } catch (err) {
    status(err.message, true);
  }
}

$('filter').addEventListener('input', render);
load().catch((err) => status(err.message, true));
