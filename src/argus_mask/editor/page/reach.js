// fetch() to this editor, with a reason a person can act on when the editor itself does not answer.
// A browser says only "NetworkError when attempting to fetch resource" (Firefox) or "Failed to fetch" (Chrome)
// when the process behind the page has stopped: after a reboot, a crash or a restart in progress.

export const unreachable = () =>
  `The editor at ${location.host} does not answer: it is not running, or is restarting. ` +
  'Start it on its host (`systemctl --user start argus-mask-editor`, or `argus-mask editor`; ' +
  'see deploy/README.md), then reload this page.';

const NETWORK_ERR = /^(?:failed to fetch|networkerror\b|load failed|fetch failed)/i;

export async function reach(url, options) {
  try {
    return await fetch(url, options);
  } catch (err) {
    if (err?.name === 'AbortError') throw err;
    const msg = err?.message || '';
    if (err instanceof TypeError && NETWORK_ERR.test(msg)) {
      throw new Error(`${unreachable()} (${msg})`, { cause: err });
    }
    throw err;
  }
}

// A refusal's detail as words: FastAPI's string, a validation list flattened, anything else as JSON.
export function detailOf(body, reply) {
  const raw = body?.detail;
  if (Array.isArray(raw)) {
    const joined = raw.map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('; ');
    if (joined) return joined;
  }
  if (raw && typeof raw === 'object') return JSON.stringify(raw);
  if (raw !== undefined && raw !== null && String(raw) !== '') return String(raw);
  return reply?.statusText || `HTTP ${reply?.status ?? 'error'}`;
}

// GET or send JSON; a refusal's detail becomes the Error, and its HTTP status the Error's `status`.
export async function json(url, options) {
  const reply = await reach(url, options);
  const body = await reply.json().catch(() => ({}));
  if (!reply.ok) throw Object.assign(new Error(detailOf(body, reply)), { status: reply.status });
  return body;
}

export const $ = (id) => document.getElementById(id);

// aria-* (and anything that is no property of the element) is an attribute. Empty children are skipped.
export const el = (tag, props = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key.includes('-') || !(key in node)) node.setAttribute(key, value);
    else node[key] = value;
  }
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
};

export function status(text, bad = false) {
  const node = $('status');
  if (!node) return;
  node.textContent = text || '';
  node.classList.toggle('bad', !!bad);
}
