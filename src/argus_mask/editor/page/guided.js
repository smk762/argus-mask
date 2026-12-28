// Guided head builder (#174): one page that reads the build record and runs each step.
// Everything shown (checks, scores, refusals, blockers) comes from GET /guided/{id}. The page never invents a verdict.

import { Stage, talkReady } from './stage.js';
import { json, reach } from './reach.js';

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    // aria-* (and anything that is no property of the element) is an attribute.
    if (key.includes('-') || !(key in node)) node.setAttribute(key, value);
    else node[key] = value;
  }
  node.append(...children);
  return node;
};
const enc = encodeURIComponent;

function status(text, bad = false) {
  const node = $('status');
  node.textContent = text || '';
  node.classList.toggle('bad', !!bad);
}


const CANDIDATE_STEPS = ['source', 'portrait', 'build', 'likeness', 'rest', 'turns', 'speech', 'age'];
const EVAL_STEPS = ['likeness', 'rest', 'turns', 'speech', 'age'];
const VERDICT_CLASS = {
  passed: 'good', overruled: 'good', advisory: 'warn', stale: 'stale',
  refused: 'bad', failed: 'bad', not_checked: 'bad', missing: '',
};

let catalog = null;   // GET /guided
let record = null;    // GET /guided/{id} view
let buildId = null;
let activeCandidate = null;
const pending = new Set();  // candidates named here that the record does not have yet
let previews = [];          // pick previews to start once their cards are in the document
let workspaceRender = 0;    // bumped on each workspace/scene render so stale async panels stand down
const stages = new Map();   // `${build}/${candidate}` (or `scene:` + that) -> its preview Stage

function stepMeta(name) {
  return (catalog?.steps || []).find((s) => s.name === name) || { name, about: name, needs: [] };
}

function resultOf(step, candidate) {
  if (!record) return null;
  const want = candidate ?? null;
  return record.results.find((r) => r.step === step && (r.candidate ?? null) === want) || null;
}

function fileUrl(file) {
  return `/guided/${enc(buildId)}/file/${file.split('/').map(enc).join('/')}`;
}

function badge(statusName) {
  return el('span', { className: `badge ${VERDICT_CLASS[statusName] || ''}`, textContent: statusName });
}

// What the server lets a person overrule (guided.py's Check.overrulable): an advisory, or a check that could not
// run and is not required. A refusal or a failure is never shown as overruled, whatever the record lists.
const overrulable = (c) => c.verdict === 'advisory' || (c.verdict === 'not_checked' && c.required === false);

function checksList(result) {
  if (!result?.checks?.length) return el('p', { className: 'hint', textContent: 'No checks yet.' });
  const overruled = new Set((result.overruled || []).map((o) => o.check));
  const box = el('div', { className: 'checks' });
  for (const c of result.checks) {
    const row = el('div', { className: `check ${c.verdict}` });
    row.append(
      el('span', { className: 'name', textContent: c.name }),
      el('span', { className: 'reason', textContent: c.reason || c.verdict }),
    );
    if (overrulable(c) && !overruled.has(c.name)) {
      const btn = el('button', { type: 'button', className: 'small', textContent: 'Overrule' });
      btn.onclick = () => overrule(result.step, result.candidate, c.name);
      row.append(btn);
    } else if (overrulable(c) && overruled.has(c.name)) {
      const why = (result.overruled || []).find((o) => o.check === c.name);
      row.append(el('span', { className: 'badge good', textContent: 'overruled', title: why?.reason || '' }));
    } else {
      row.append(el('span', { textContent: '' }));
    }
    box.append(row);
  }
  return box;
}

function scoresLine(result) {
  if (!result?.scores || !Object.keys(result.scores).length) return null;
  const line = el('div', { className: 'scores' });
  for (const [k, v] of Object.entries(result.scores)) {
    line.append(el('span', {}, `${k}: `, el('b', { textContent: typeof v === 'number' ? v.toFixed(3) : String(v) })));
  }
  return line;
}

function artThumbs(result) {
  const files = [...(result?.inputs || []), ...(result?.outputs || [])].filter((a) => a.file && /\.(png|jpe?g|webp)$/i.test(a.file));
  if (!files.length) return null;
  const row = el('div', { className: 'arts' });
  for (const a of files) {
    row.append(el('img', { src: fileUrl(a.file), alt: a.name, title: a.name, loading: 'lazy' }));
  }
  return row;
}

async function overrule(step, candidate, check) {
  const reason = window.prompt(`Why overrule ${step}/${check}?`);
  if (!reason || !reason.trim()) return;
  const path = candidate
    ? `/guided/${enc(buildId)}/candidates/${enc(candidate)}/overrule`
    : `/guided/${enc(buildId)}/overrule`;
  try {
    await json(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ step, check, reason: reason.trim() }),
    });
    status(`Overruled ${check} on ${step}.`);
    await reload();
  } catch (err) {
    status(err.message, true);
  }
}

const POLL_MS = 400;        // between looks at a job: at first
const POLL_MAX_MS = 5000;   // and at most, for one that runs long (a LAM build takes minutes)
const POLL_ERRORS = 5;      // looks in a row that may fail before the job is lost sight of
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Follow a job until it ends, however long it runs: for *build*, whichever build is open by then. A look that fails
// is tried again; after POLL_ERRORS in a row the job is lost sight of (it may still be running), and that is thrown.
async function pollJob(job, build = buildId, wait = sleep) {
  let current = job;
  let delay = POLL_MS;
  let errors = 0;
  while (current.state === 'queued' || current.state === 'running') {
    await wait(delay);
    delay = Math.min(POLL_MAX_MS, delay * 1.25);
    try {
      current = await json(`/guided/${enc(build)}/jobs/${enc(current.id)}`);
      errors = 0;
    } catch (err) {
      errors += 1;
      if (errors >= POLL_ERRORS) throw new Error(`lost sight of the job, which may still be running: ${err.message}`);
      continue;
    }
    if (build === buildId) {
      status(`${current.kind || 'job'}: ${current.state}${current.progress != null ? ` (${current.progress})` : ''}`);
    }
  }
  return current;
}

async function runJob(path, body) {
  const build = buildId;
  let started;
  try {
    started = await json(path, {
      method: 'POST',
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (err) {
    status(err.message, true);
    return null;
  }
  status(`Started ${started.kind || 'job'}…`);
  let done = null;
  let lost = null;
  try {
    done = await pollJob(started, build);
  } catch (err) {
    lost = err;
  }
  // Whatever became of the job, the page shows what the server has now.
  await reload().catch((err) => { lost ||= err; });
  if (build !== buildId) return done;   // another build is open: its status line is not this job's
  if (lost) status(lost.message, true);
  else if (done.state === 'done') status(`${done.kind || 'job'} done.`);
  else status(`${done.kind || 'job'}: ${done.state}${done.error ? ` — ${done.error}` : ''}`, done.state !== 'stopped');
  return done;
}

function candidateState(candidate) {
  return record?.candidates?.[candidate] || { steps: {}, pick: [] };
}

function renderCandidateTabs() {
  const bar = $('candidates');
  bar.replaceChildren();
  const known = Object.keys(record?.candidates || {});
  for (const name of known) pending.delete(name);
  const names = [...known, ...pending];
  if (!names.length) {
    activeCandidate = 'c1';
    bar.append(el('span', { className: 'hint', textContent: 'No candidates yet — add a source below as c1.' }));
    return;
  }
  if (!names.includes(activeCandidate)) activeCandidate = names[0];
  for (const name of names) {
    const btn = el('button', {
      type: 'button',
      role: 'tab',
      className: name === activeCandidate ? 'on' : '',
      textContent: name,
      'aria-selected': name === activeCandidate ? 'true' : 'false',
    });
    btn.onclick = () => { activeCandidate = name; renderWorkspace(); };
    bar.append(btn);
  }
  const add = el('button', { type: 'button', className: 'small', textContent: '+ candidate' });
  add.onclick = () => {
    const next = window.prompt('Candidate id', `c${names.length + 1}`);
    if (!next || !/^[a-z0-9][a-z0-9_\-]{0,63}$/.test(next)) return;
    pending.add(next);
    activeCandidate = next;
    renderWorkspace();
  };
  bar.append(add);
}

function stepShell(name, statusName, body) {
  const meta = stepMeta(name);
  const section = el('section', { className: 'step', 'aria-labelledby': `step-${name}` });
  const title = el('h2', { id: `step-${name}` }, name, ' ', badge(statusName || 'missing'));
  section.append(title, el('p', { className: 'about', textContent: meta.about || '' }));
  for (const node of body) if (node) section.append(node);
  return section;
}

function sourcePanel(candidate) {
  const state = candidateState(candidate).steps.source || { status: 'missing', blockers: [] };
  const result = resultOf('source', candidate);
  const body = [];
  if (state.blockers?.length) body.push(el('p', { className: 'blockers', textContent: state.blockers.join('; ') }));
  if (result) {
    body.push(checksList(result), artThumbs(result));
    const kind = result.data?.kind;
    if (kind) body.push(el('p', { className: 'hint', textContent: `kind ${kind}${result.data.source ? ` · ${result.data.source}` : ''}` }));
  }

  const gen = el('form', { className: 'stack', 'aria-label': 'Generate source portraits' });
  gen.append(el('strong', { textContent: 'Generate' }));
  const fields = el('div', { className: 'fields' });
  const age = el('input', { id: 'src-age', type: 'number', min: 18, max: 120, value: 28, required: true });
  const style = el('select', { id: 'src-style' });
  for (const s of (catalog?.styles || ['character'])) style.append(new Option(s, s));
  const seeds = el('input', { id: 'src-seeds', value: '1 2 3 4', required: true });
  const hair = el('input', { id: 'src-hair', maxlength: 200 });
  const clothes = el('input', { id: 'src-clothes', maxlength: 200 });
  const eyes = el('input', { id: 'src-eyes', maxlength: 200 });
  const description = el('input', { id: 'src-desc', maxlength: 500 });
  fields.append(
    el('label', {}, 'Age (18+)', age),
    el('label', {}, 'Style', style),
    el('label', {}, 'Seeds', seeds),
    el('label', {}, 'Hair', hair),
    el('label', {}, 'Clothes', clothes),
    el('label', {}, 'Eyes', eyes),
  );
  gen.append(fields, el('label', {}, 'Description', description));
  const genBtn = el('button', { type: 'submit', className: 'primary', textContent: 'Generate batch' });
  gen.append(genBtn);
  gen.onsubmit = async (ev) => {
    ev.preventDefault();
    await runJob(`/guided/${enc(buildId)}/source/generate`, {
      age: Number(age.value), style: style.value, seeds: seeds.value.trim(),
      hair: hair.value, clothes: clothes.value, eyes: eyes.value, description: description.value,
    });
  };
  body.push(gen);

  const dark = el('details', {});
  dark.append(el('summary', { textContent: 'Pick a darkroom record' }));
  const recordsBox = el('div', { className: 'records' });
  const loadRec = el('button', { type: 'button', className: 'small', textContent: 'Load passed records' });
  loadRec.onclick = async () => {
    try {
      const listed = await json('/guided/darkroom/records?page_size=50');
      recordsBox.replaceChildren();
      const items = listed.records || listed.items || listed.results || [];
      if (!items.length) recordsBox.append(el('p', { className: 'hint', textContent: 'No passed records.' }));
      for (const rec of items) {
        const id = rec.id || rec.record_id;
        const btn = el('button', { type: 'button', textContent: `${id}${rec.style ? ` · ${rec.style}` : ''}` });
        btn.onclick = async () => {
          try {
            await json(`/guided/${enc(buildId)}/candidates/${enc(candidate)}/source/pick`, {
              method: 'POST', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ record_id: id }),
            });
            status(`Picked darkroom record ${id}.`);
            await reload();
          } catch (err) { status(err.message, true); }
        };
        recordsBox.append(btn);
      }
    } catch (err) { status(err.message, true); }
  };
  dark.append(loadRec, recordsBox);
  body.push(dark);

  const up = el('form', { className: 'stack', 'aria-label': 'Upload a portrait' });
  up.append(el('strong', { textContent: 'Upload' }));
  const file = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', required: true });
  const kind = el('select');
  for (const k of ['personal', 'synthetic', 'consented']) kind.append(new Option(k, k));
  const sourceText = el('input', { maxlength: 500, placeholder: 'where it came from' });
  const license = el('input', { maxlength: 200 });
  up.append(
    el('label', {}, 'Portrait', file),
    el('label', {}, 'Kind', kind),
    el('label', {}, 'Source', sourceText),
    el('label', {}, 'Licence', license),
  );
  up.append(el('button', { type: 'submit', textContent: 'Upload' }));
  up.onsubmit = async (ev) => {
    ev.preventDefault();
    if (!file.files?.[0]) return;
    const data = new FormData();
    data.append('file', file.files[0]);
    data.append('kind', kind.value);
    data.append('source', sourceText.value);
    data.append('license', license.value);
    try {
      const reply = await reach(`/guided/${enc(buildId)}/candidates/${enc(candidate)}/source/upload`, { method: 'POST', body: data });
      const bodyJson = await reply.json().catch(() => ({}));
      if (!reply.ok) throw new Error(String(bodyJson.detail || reply.statusText));
      status('Portrait uploaded.');
      await reload();
    } catch (err) { status(err.message, true); }
  };
  body.push(up);

  const restyle = el('form', { className: 'row', 'aria-label': 'Restyle source' });
  const rStyle = el('select');
  for (const s of (catalog?.styles || ['character'])) rStyle.append(new Option(s, s));
  restyle.append(el('label', {}, 'Restyle to', rStyle), el('button', { type: 'submit', textContent: 'Restyle' }));
  restyle.onsubmit = async (ev) => {
    ev.preventDefault();
    await runJob(`/guided/${enc(buildId)}/candidates/${enc(candidate)}/source/restyle`, { style: rStyle.value });
  };
  body.push(restyle);

  return stepShell('source', state.status, body);
}

function portraitPanel(candidate) {
  const state = candidateState(candidate).steps.portrait || { status: 'missing', blockers: [] };
  const result = resultOf('portrait', candidate);
  const body = [];
  if (state.blockers?.length) body.push(el('p', { className: 'blockers', textContent: state.blockers.join('; ') }));
  if (result) body.push(checksList(result), artThumbs(result), scoresLine(result));
  const actions = el('div', { className: 'actions' });
  const run = el('button', { type: 'button', className: 'primary', textContent: 'Run portrait checks' });
  run.disabled = state.blockers?.some((b) => b.includes('source')) && state.status === 'missing';
  run.onclick = () => runJob(`/guided/${enc(buildId)}/portrait`, { candidates: [candidate] });
  actions.append(run);
  if (catalog?.portrait && catalog.portrait.ready === false) {
    actions.append(el('span', { className: 'hint', textContent: catalog.portrait.reason || 'portrait checks not ready' }));
  }
  body.push(actions);
  return stepShell('portrait', state.status, body);
}

function buildPanel(candidate) {
  const state = candidateState(candidate).steps.build || { status: 'missing', blockers: [] };
  const result = resultOf('build', candidate);
  const body = [];
  if (state.blockers?.length) body.push(el('p', { className: 'blockers', textContent: state.blockers.join('; ') }));
  if (result) body.push(checksList(result), artThumbs(result), scoresLine(result));
  const actions = el('div', { className: 'actions' });
  const run = el('button', { type: 'button', className: 'primary', textContent: 'Build LAM head' });
  run.disabled = !!state.blockers?.length && state.status === 'missing';
  run.onclick = () => runJob(`/guided/${enc(buildId)}/candidates/${enc(candidate)}/build`, { fit_shape: false });
  const fit = el('button', { type: 'button', textContent: 'Build + fit shape' });
  fit.disabled = run.disabled;
  fit.onclick = () => runJob(`/guided/${enc(buildId)}/candidates/${enc(candidate)}/build`, { fit_shape: true });
  actions.append(run, fit);
  if (catalog?.lam && catalog.lam.ready === false) {
    actions.append(el('span', { className: 'hint', textContent: catalog.lam.reason || 'LAM not ready' }));
  }
  body.push(actions);
  return stepShell('build', state.status, body);
}

function evalPanel(step, candidate) {
  const state = candidateState(candidate).steps[step] || { status: 'missing', blockers: [] };
  const result = resultOf(step, candidate);
  const body = [];
  if (state.blockers?.length) body.push(el('p', { className: 'blockers', textContent: state.blockers.join('; ') }));
  if (result) {
    if (result.status === 'stale') body.push(el('p', { className: 'blockers', textContent: 'This result is stale — run it again.' }));
    body.push(checksList(result), artThumbs(result), scoresLine(result));
    if (step === 'turns' && result.data?.limits) {
      const L = result.data.limits;
      body.push(el('p', { className: 'hint', textContent: `limits yaw ${L.yaw}° / up ${L.pitch_up}° / down ${L.pitch_down}°` }));
    }
  }
  const actions = el('div', { className: 'actions' });
  const label = { likeness: 'Score likeness', rest: 'Fit rest set', turns: 'Measure turns', speech: 'Speech eval', age: 'Read age' }[step];
  const run = el('button', { type: 'button', className: 'primary', textContent: label });
  run.disabled = !!state.blockers?.length && state.status === 'missing';
  run.onclick = () => runJob(`/guided/${enc(buildId)}/candidates/${enc(candidate)}/${step}`);
  actions.append(run);
  const svc = catalog?.[step];
  if (svc && svc.ready === false) actions.append(el('span', { className: 'hint', textContent: svc.reason || `${step} not ready` }));
  body.push(actions);
  return stepShell(step, state.status, body);
}

function pickPanel() {
  const face = record?.face?.pick || { status: 'missing', candidate: null };
  const body = [];
  body.push(el('p', { className: 'hint', textContent: 'Compare settled candidates. Preview uses the screen camera (look / motion / splat).' }));
  if (face.candidate) body.push(el('p', { className: 'hint', textContent: `Picked: ${face.candidate}` }));

  const grid = el('div', { id: 'pick-grid' });
  const names = Object.keys(record?.candidates || {});
  for (const name of names) {
    const blockers = record.candidates[name].pick || [];
    const card = el('article', {
      className: `pick-card${blockers.length ? '' : ' ready'}${face.candidate === name ? ' picked' : ''}`,
      'aria-label': `Candidate ${name}`,
    });
    const top = el('div', { className: 'top' }, el('strong', { textContent: name }));
    if (!blockers.length) top.append(el('span', { className: 'badge good', textContent: 'ready' }));
    else top.append(el('span', { className: 'badge warn', textContent: 'blocked', title: blockers.join('; ') }));
    card.append(top);

    const portrait = resultOf('source', name)?.outputs?.find((a) => a.file);
    const render = resultOf('build', name)?.outputs?.find((a) => a.name === 'render' && a.file);
    const pics = el('div', { className: 'portrait-row' });
    if (portrait) pics.append(el('img', { src: fileUrl(portrait.file), alt: `${name} portrait` }));
    if (render) pics.append(el('img', { src: fileUrl(render.file), alt: `${name} head render` }));
    card.append(pics);

    const scoreBits = el('div', { className: 'scores' });
    for (const step of EVAL_STEPS) {
      const r = resultOf(step, name);
      const st = candidateState(name).steps[step]?.status || 'missing';
      scoreBits.append(el('span', {}, `${step}: `, el('b', { textContent: st })));
      if (r?.scores) {
        for (const [k, v] of Object.entries(r.scores).slice(0, 2)) {
          scoreBits.append(el('span', {}, `${k}=`, el('b', { textContent: typeof v === 'number' ? v.toFixed(2) : String(v) })));
        }
      }
    }
    card.append(scoreBits);
    if (blockers.length) card.append(el('p', { className: 'blockers', textContent: blockers.join('; ') }));

    const stageBox = el('div', { className: 'stage' });
    const poses = el('div', { className: 'poses' });
    card.append(stageBox, poses);

    const pickBtn = el('button', { type: 'button', className: 'primary', textContent: face.candidate === name ? 'Picked' : 'Pick this head' });
    pickBtn.disabled = blockers.length > 0 || face.candidate === name;
    pickBtn.onclick = async () => {
      try {
        await json(`/guided/${enc(buildId)}/pick`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ candidate: name }),
        });
        status(`Picked ${name}.`);
        await reload();
      } catch (err) { status(err.message, true); }
    };
    card.append(pickBtn);
    grid.append(card);

    previews.push(() => previewCandidate(name, stageBox, poses, !blockers.length));
  }
  if (!names.length) grid.append(el('p', { className: 'hint', textContent: 'Add a candidate and settle its evals first.' }));
  body.push(grid);
  return stepShell('pick', face.status, body);
}

function scenePanel() {
  const face = record?.face?.scene || { status: 'missing', blockers: [] };
  const result = resultOf('scene', null);
  const body = [];
  body.push(el('p', {
    className: 'hint',
    textContent: 'Backdrop and shot as Saved faces uses them. A pale floor under the bust warns (garden’s path).',
  }));
  if (face.blockers?.length) body.push(el('p', { className: 'blockers', textContent: face.blockers.join('; ') }));
  if (result) {
    body.push(checksList(result), scoresLine(result));
    const chosen = result.data || {};
    body.push(el('p', {
      className: 'hint',
      textContent: `Recorded: ${chosen.scene || 'plain background'}${chosen.shot ? `, shot ${chosen.shot}` : ''}`,
    }));
  }

  const form = el('form', { className: 'stack', 'aria-label': 'Background and shot' });
  const sceneSel = el('select', { id: 'scene-name' });
  sceneSel.append(new Option('None: a plain background', ''));
  const shotSel = el('select', { id: 'scene-shot' });
  shotSel.append(
    new Option('Shot: as the background suits', ''),
    new Option('Shot: close, head and shoulders', 'close'),
    new Option('Shot: wide, a floating head', 'wide'),
  );
  if (result?.data) {
    sceneSel.value = result.data.scene || '';
    shotSel.value = result.data.shot || '';
  }
  form.append(
    el('label', {}, 'Backdrop', sceneSel),
    el('label', {}, 'Shot', shotSel),
  );
  const previewHost = el('div', { className: 'stage', style: 'max-width:320px;min-height:280px;aspect-ratio:5/6;background:#0a0c10;border-radius:8px;overflow:hidden' });
  const poses = el('div', { className: 'poses' });
  form.append(previewHost, poses);

  const blocked = !!face.blockers?.length && face.status === 'missing';
  const shotShown = !result?.data?.shot || shotSel.value === result.data.shot;
  let shotPicked = false;
  shotSel.onchange = () => { shotPicked = true; };
  let scenesLoaded = false;
  const save = el('button', { type: 'submit', className: 'primary', textContent: 'Keep background' });
  save.disabled = true;
  form.append(save);
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const scene = (scenesLoaded ? sceneSel.value : sceneSel.value || result?.data?.scene) || null;
    const shot = (shotShown || shotPicked ? shotSel.value : shotSel.value || result?.data?.shot) || null;
    try {
      await json(`/guided/${enc(buildId)}/scene`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scene, shot }),
      });
      status(`Scene set to ${scene || 'plain'}${shot ? ` / ${shot}` : ''}.`);
      await reload();
    } catch (err) { status(err.message, true); }
  };
  body.push(form);

  // Load scene list and preview the picked head over the chosen backdrop. A newer render (candidate switch, refresh,
  // reload) or another build opened meanwhile owns the page (its record, its status, its scene stage): this one stops
  // at the first check that finds it gone.
  const forBuild = buildId;
  const render = ++workspaceRender;
  const moved = () => buildId !== forBuild || workspaceRender !== render || previewHost.isConnected === false;
  void (async () => {
    try {
      const scenes = await json('/scenes');
      if (moved()) return;
      // The recorded scene had no option to select until now; one chosen meanwhile stands.
      const keep = sceneSel.value || result?.data?.scene || '';
      while (sceneSel.options.length > 1) sceneSel.remove(1);
      for (const s of scenes) {
        sceneSel.append(new Option(
          `${s.title} (${s.name}${s.built_in ? '' : ', yours'})${s.cleared ? '' : ': own screens only'}`,
          s.name,
        ));
      }
      sceneSel.value = keep;
      scenesLoaded = true;
      save.disabled = blocked;
    } catch (err) { if (!moved()) status(err.message, true); }
    if (moved()) return;
    const picked = record?.picked;
    if (!picked) {
      previewHost.textContent = 'Pick a candidate first.';
      return;
    }
    const build = resultOf('build', picked);
    if (!build?.outputs?.some((a) => a.name === 'head')) {
      previewHost.textContent = 'No head for the picked candidate.';
      return;
    }
    try {
      const stage = await showHead(`scene:${forBuild}/${picked}`, picked, previewHost);
      if (!stage || moved()) return;   // a newer render, or another build, owns this stage now
      stage.pose = 'speak';
      stage.poseButtons(poses);
      const apply = () => {
        if (moved()) return;
        stage.setScene(sceneSel.value || '').catch((err) => { if (!moved()) status(err.message, true); });
        stage.setShot(shotSel.value || '');
      };
      sceneSel.onchange = apply;
      shotSel.onchange = () => { shotPicked = true; apply(); };
      apply();
    } catch (err) {
      if (!moved()) previewHost.textContent = `Preview failed: ${err.message}`;
    }
  })();

  return stepShell('scene', face.status, body);
}

function savePanel() {
  const face = record?.face?.save || { status: 'missing', blockers: [] };
  const result = resultOf('save', null);
  const body = [];
  body.push(el('p', {
    className: 'hint',
    textContent: 'Writes the picked head into assets with its record beside it. A look-alike check makes a cleared face demo_ready.',
  }));
  if (face.blockers?.length) body.push(el('p', { className: 'blockers', textContent: face.blockers.join('; ') }));
  if (result) {
    body.push(checksList(result), scoresLine(result));
    const d = result.data || {};
    body.push(el('p', {
      className: 'hint',
      textContent: `Saved as ${d.face || '—'}${d.demo_ready ? ' (demo_ready)' : ''}`,
    }));
  }

  const form = el('form', { className: 'stack', 'aria-label': 'Save the face' });
  const name = el('input', { id: 'save-name', maxlength: 80, value: record?.name || '' });
  const notes = el('textarea', { id: 'save-notes', rows: 2, maxlength: 4000 });
  const who = el('input', { id: 'la-who', maxlength: 200, placeholder: 'e.g. the maintainer' });
  const at = el('input', { id: 'la-at', type: 'date' });
  const how = el('input', { id: 'la-how', maxlength: 500, placeholder: 'e.g. Bing visual search of the portrait' });
  const found = el('textarea', { id: 'la-found', rows: 2, maxlength: 2000, placeholder: 'what was found' });
  form.append(
    el('label', {}, 'Display name', name),
    el('label', {}, 'Notes', notes),
    el('strong', { textContent: 'Look-alike check (for the demo)' }),
    el('label', {}, 'Who', who),
    el('label', {}, 'When', at),
    el('label', {}, 'How', how),
    el('label', {}, 'Found', found),
  );
  const btn = el('button', { type: 'submit', className: 'primary', textContent: 'Save face' });
  btn.disabled = !!face.blockers?.length && face.status === 'missing';
  form.append(btn);
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const bodyJson = { name: name.value.trim(), notes: notes.value.trim() };
    const lookalike = {
      who: who.value.trim(),
      at: at.value,
      how: how.value.trim(),
      found: found.value.trim(),
    };
    const filled = Object.values(lookalike).filter(Boolean);
    if (filled.length && filled.length < 4) {
      const missing = Object.entries(lookalike).filter(([, value]) => !value).map(([key]) => key);
      status(`The look-alike check is incomplete: fill ${missing.join(', ')}, or clear every look-alike field.`, true);
      return;
    }
    if (filled.length === 4) bodyJson.lookalike = lookalike;
    try {
      await json(`/guided/${enc(buildId)}/save`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(bodyJson),
      });
      status(`Saved ${buildId}.`);
      await reload();
    } catch (err) { status(err.message, true); }
  };
  body.push(form);
  return stepShell('save', face.status, body);
}

// A candidate's fitted rest set for a preview stage, or none. Always set: a stage outlives a render, and a rest
// that ran again since (or none) would otherwise animate with the rest set of the one before.
function restOf(rest) {
  return rest?.data?.weights ? { weights: rest.data.weights, life: rest.data.life ?? 1 } : null;
}

// Let go of the preview stages *keep(build, candidate)* refuses: each holds a head and a WebGL context, and a page
// has only so many (about 16) before the browser drops the oldest and its preview goes blank.
function dropStages(keep) {
  for (const [key, stage] of stages) {
    const bare = key.replace(/^scene:/, '');
    const at = bare.lastIndexOf('/');
    if (keep(bare.slice(0, at), bare.slice(at + 1))) continue;
    stage.dispose();
    stages.delete(key);
  }
}

// The stages this build's record still has a candidate for (or one named here, on its way), and no others.
function keepRecorded() {
  dropStages((build, candidate) => build === buildId && (candidate in (record?.candidates || {}) || pending.has(candidate)));
}

// A candidate's head on the preview stage under *key*, in *host*: the stage if this call still owns it, else null.
// Every render calls this again, so: one stage per build and candidate (c1 of another build is another head); a
// head already shown, or on its way, with the same sha256 and limits is not fetched again; and only the latest
// call goes on to pose it, since an earlier one's panel is gone.
async function showHead(key, candidate, host) {
  if (host?.isConnected === false) return null;
  let stage = stages.get(key);
  if (!stage) {
    stage = new Stage();
    stages.set(key, stage);
  }
  const call = (stage.call = Symbol('showHead'));
  stage.attach(host);
  stage.setRest(restOf(resultOf('rest', candidate)));
  const limits = resultOf('turns', candidate)?.data?.limits || null;
  const head = resultOf('build', candidate)?.outputs?.find((a) => a.name === 'head');
  const want = JSON.stringify([head?.sha256 ?? null, limits]);
  if (stage.want !== want) {
    stage.want = want;
    const url = `/guided/${enc(buildId)}/candidates/${enc(candidate)}/head.zip`;
    stage.ready = talkReady.then(() => stage.load(url, {}, 'lam-splat', { limits }));
    stage.ready.catch(() => { if (stage.want === want) stage.want = null; });   // a failed load is tried again
  }
  const loaded = await stage.ready;
  return loaded !== false && stage.call === call && host?.isConnected !== false ? stage : null;
}

async function previewCandidate(candidate, host, posesBar, ready) {
  if (!ready) {
    host.textContent = 'Settle likeness, rest, turns, speech and age to preview.';
    return;
  }
  const build = resultOf('build', candidate);
  if (!build?.outputs?.some((a) => a.name === 'head')) {
    host.textContent = 'No head yet.';
    return;
  }
  try {
    const stage = await showHead(`${buildId}/${candidate}`, candidate, host);
    if (!stage) return;   // a newer render owns this stage now
    stage.pose = 'speak';
    stage.poseButtons(posesBar);
  } catch (err) {
    host.textContent = `Preview failed: ${err.message}`;
  }
}

function renderWorkspace() {
  workspaceRender += 1;
  if (!record) {
    $('workspace').hidden = true;
    return;
  }
  $('workspace').hidden = false;
  $('build-title').textContent = `${record.name || record.id} (${record.id})`;
  renderCandidateTabs();
  const steps = $('steps');
  steps.replaceChildren();
  const c = activeCandidate || 'c1';
  previews = [];
  steps.append(
    sourcePanel(c),
    portraitPanel(c),
    buildPanel(c),
    ...EVAL_STEPS.map((s) => evalPanel(s, c)),
    pickPanel(),
    scenePanel(),
    savePanel(),
  );
  for (const start of previews) void start();  // the cards are in the document now, so a stage has a size
}

function renderBuildList() {
  const list = $('build-list');
  list.replaceChildren();
  const builds = catalog?.builds || [];
  if (!builds.length) list.append(el('p', { className: 'hint', textContent: 'No builds yet.' }));
  for (const b of builds) {
    const chip = el('button', {
      type: 'button',
      className: `build-chip${b.id === buildId ? ' on' : ''}`,
      role: 'listitem',
    });
    chip.append(
      el('span', { className: 'id', textContent: b.id }),
      el('span', { textContent: b.name || '' }),
      el('span', { className: 'badge', textContent: b.picked ? `picked ${b.picked}` : `${(b.candidates || []).length} cand.` }),
    );
    chip.onclick = () => openBuild(b.id);
    list.append(chip);
  }
  if (catalog?.refused && Object.keys(catalog.refused).length) {
    list.append(el('p', { className: 'err', textContent: `Unreadable: ${Object.entries(catalog.refused).map(([k, v]) => `${k}: ${v}`).join('; ')}` }));
  }
}

// A build's record is shown only under its own id: a reply that arrives after another build was opened is dropped,
// or its candidates would be drawn over routes that go to the other build.
async function openBuild(id) {
  if (id !== buildId) {
    pending.clear();
    record = null;   // the build before is not this one's record while this one loads
    dropStages((build) => build === id);   // the build before's previews are gone with its panels
  }
  buildId = id;
  history.replaceState(null, '', `?id=${enc(id)}`);
  renderBuildList();
  renderWorkspace();
  try {
    const loaded = await json(`/guided/${enc(id)}`);
    if (id !== buildId) return;
    record = loaded;
    keepRecorded();
    status(`Loaded ${id}.`);
    renderBuildList();
    renderWorkspace();
  } catch (err) {
    if (id !== buildId) return;
    record = null;
    status(err.message, true);
    renderWorkspace();
  }
}

async function reload() {
  catalog = await json('/guided');
  renderBuildList();
  const id = buildId;
  if (id) {
    const loaded = await json(`/guided/${enc(id)}`);
    if (id !== buildId) return;
    record = loaded;
    keepRecorded();
    renderWorkspace();
  }
}

$('create').onsubmit = async (ev) => {
  ev.preventDefault();
  const id = $('new-id').value.trim();
  const name = $('new-name').value.trim();
  try {
    await json('/guided', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, name }),
    });
    $('new-id').value = '';
    $('new-name').value = '';
    status(`Created ${id}.`);
    await reload();
    await openBuild(id);
  } catch (err) { status(err.message, true); }
};

$('refresh').onclick = () => reload().catch((err) => status(err.message, true));

(async () => {
  try {
    catalog = await json('/guided');
    renderBuildList();
    const want = new URLSearchParams(location.search).get('id');
    if (want) await openBuild(want);
    else status(`${(catalog.builds || []).length} build(s).`);
  } catch (err) {
    status(err.message, true);
  }
})();
