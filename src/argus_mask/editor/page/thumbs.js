// Stills of faces for cards and lists. The editor keeps one per face (/thumb): the first page to need it
// renders it and sends it back, and from then on it is a plain image. One hidden stage renders the missing
// ones in turn. Saved faces and Broadcast both use it.

import { Stage, modelUrl } from './stage.js';
import { reach } from './reach.js';

let stage = null;   // made on first use: a page that shows no still builds no WebGL context
const WIDTH = 480, HEIGHT = 576;  // big enough to enlarge; lists show it small
let queue = Promise.resolve();

// The URL of a still of *id* (from the editor's `place`: 'export' or 'preview'), at rest: the stored picture,
// or one rendered now (a data URL). Rejects with the reason when the face cannot be loaded.
export async function still(id, place = 'export') {
  const stored = `/thumb/${encodeURIComponent(id)}?from=${place}`;
  const found = await reach(stored, { cache: 'no-cache' });
  if (found.ok) return URL.createObjectURL(await found.blob());
  const turn = queue.then(() => render(id, place));
  queue = turn.catch(() => {});
  return turn;
}

async function render(id, place) {
  const reply = await reach(`/face/${encodeURIComponent(id)}?from=${place}`);
  const manifest = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(String(manifest.detail ?? reply.statusText));
  if (!manifest.model?.sha256) throw new Error(`${id} has no model`);
  stage ??= new Stage({ animate: false });
  await stage.load(modelUrl(id, manifest, `from=${place}&v=${manifest.model.sha256}`), manifest.framing || {}, manifest.model.format, { limits: manifest.limits });
  const url = await stage.snapshot(WIDTH, HEIGHT);
  // Kept for the next page. One that cannot be (a read-only editor) is still shown here.
  const body = await (await fetch(url)).blob();
  // Nor is a token asked for: nobody pressed anything.
  await reach(`/thumb/${encodeURIComponent(id)}?from=${place}&model=${manifest.model.sha256}`,
    { method: 'PUT', headers: { 'Content-Type': 'image/jpeg' }, body }, { ask: false }).catch(() => {});
  return url;
}
