// A walk that never got a clip playing passes every property in spec.ts without trying one. This fails such a run:
// each state the properties are about has to have been seen. Its input is what
// `bombadil trace --json out` prints. Usage: node reached.mjs trace.jsonl
import { readFileSync } from 'node:fs';

const wanted = {
  'a clip playing': (p) => p.playing,
  // A page that leaves a field out has not shown it: an absent caption or scrubber is never counted as seen.
  'a caption showing': (p) => typeof p.caption === 'string' && p.caption !== '',
  'the scrubber moved': (p) => p.scrub?.value > 0,
  'the credits open': (p) => p.creditsOpen,
};
const seen = Object.fromEntries(Object.keys(wanted).map((name) => [name, 0]));
let states = 0;
for (const line of readFileSync(process.argv[2], 'utf8').split('\n')) {
  if (!line.trim()) continue;
  const page = JSON.parse(line).metadata?.snapshots?.map((s) => s.value).find((v) => v && typeof v === 'object' && 'playPressed' in v);
  if (!page) continue;
  states += 1;
  for (const [name, is] of Object.entries(wanted)) if (is(page)) seen[name] += 1;
}
console.log(`${states} states:`, Object.entries(seen).map(([name, n]) => `${name} ${n}`).join(', '));
if (!states) {
  console.error('No state in the trace holds the page that spec.ts extracts: has the format of `bombadil trace --json` changed?');
  process.exit(1);
}
const missed = Object.keys(seen).filter((name) => !seen[name]);
if (missed.length) {
  console.error(`The walk never saw ${missed.join(', ')}, so spec.ts did not test it: give it longer (TIME_LIMIT), or change demoActions.`);
  process.exit(1);
}
