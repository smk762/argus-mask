---
status: proposed
date: 2026-11-09
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [viewer, dependencies, licensing]
---

# 0004. The viewer is static ES modules with no build step; its libraries are vendored unchanged, with their licences

## Context and problem

The renderer is a browser page: mask sends frames, not pixels (`spec.md` "Decisions already made", fb954e3). The page
needs three.js, and later a Gaussian-splat renderer and JSZip for LAM heads (#66). Those can be pulled in through a
JavaScript build, or shipped as files in the package. And once shipped, a library with a bug or a trap can be patched
in place, or left as published and worked around.

## Decision drivers

- The viewer is served by the Python package itself (`GET /`), the pattern argus-survey uses for its bundled viewer
  (`spec.md` "Shape", fb954e3).
- The splat renderer has traps (its own render loop, ResizeObserver, clock-driven fade-in, a missing `neck` bone)
  that break exact recording (#66; `docs/splat-heads.md`).

## Considered options

1. **Static files, no build step, libraries vendored as published.** Chosen (`spec.md` "Shape"; #66).
2. Other options, a build step or patched copies: not recorded.

## Decision

`viewer/` is plain HTML and ES modules with no build step (fb954e3 `CLAUDE.md` "Layout"; `spec.md` "Shape").
three.js r187, Myned AI's gsplat-flame-avatar-renderer 1.4.0 and JSZip 3.10.1 are vendored under `viewer/vendor/`
unchanged, as `npm pack` gives them, with their licences, and mapped in the import map (#66; `CLAUDE.md` "Layout"
since #130). What a library gets wrong is worked around in mask's own module: `viewer/splat.js` for the splat
renderer, with each trap written down in `docs/splat-heads.md`, which says to read it before changing `splat.js` or
upgrading the renderer (#66). The epic #126 planned Spark the same way ("Vendor Spark 2.4.0 unchanged with its
licence"); that task was cancelled with route A, not changed.

The hosted demo's `demo/vendor/dh/` (dh-shared) is vendored on the same terms and not edited (`CLAUDE.md`
"Conventions & gotchas"; README "Hosted demo").

## Consequences

- Good: no JavaScript toolchain in the package or its CI; the wheel serves the viewer as files.
- Good: a vendored file is the published one, so its licence file describes it and an upgrade is a file swap.
- Bad: the viewer has little automated test. After touching `viewer/` someone must run the server, push a WAV and
  watch a browser (`spec.md` "Testing"; `CLAUDE.md` "Conventions & gotchas").
- Bad: every renderer trap lives as a workaround in `splat.js`, which an upgrade must re-check (`docs/splat-heads.md`).

## When to revisit

Not recorded. `docs/splat-heads.md` names a renderer upgrade as the point to re-check the workarounds.

## Sources

- fb954e3, `spec.md` "Decisions already made", "Shape" and "Testing"; fb954e3 `CLAUDE.md` "Layout".
- smk762/argus-mask#66 (the splat renderer, JSZip and OrbitControls vendored unchanged from `npm pack`; the traps).
- smk762/argus-mask#126 (Spark planned as vendored unchanged; cancelled with route A).
- smk762/argus-mask#130 (`CLAUDE.md` "Layout": "vendored unchanged with their licences").
- `docs/splat-heads.md`; README "Splat heads" and "Hosted demo".
