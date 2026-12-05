---
status: proposed
date: 2026-11-16
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [splat-heads, lam, licensing]
---

# 0009. Make splat heads only through `lam/`'s checked pipeline, with no research-only part and no copied LAM or VHAP code

## Context and problem

LAM's one-shot Gaussian-splat heads look a generation ahead of the mesh heads, but LAM's own pipeline cannot make a
face mask may show. Its weights are CC BY-NC 4.0, and it uses FLAME's academic model, which allows only
"non-commercial scientific research" and bars making it available to third parties; credit does not satisfy that
(#126). So when splat heads first became faces, every LAM-derived face was `personal` and never cleared (#66). Five of
LAM's and VHAP's code files carry Max-Planck's proprietary notice, and VHAP is CC BY-NC-SA (#126, #136).

## Decision drivers

- The demo shows only cleared faces, and every input's licence is recorded (#126, "Constraints that hold").
- MPI's FLAME 2023 Open (CC BY 4.0) allows the use the academic model bars (#126).
- LAM's tracker front end used parts with no licence (STAR, FaceBoxes, StyleMatte) (#127).

## Considered options

1. **Route 0: LAM on FLAME 2023 Open, every research-only or unlicensed part replaced, a synthetic portrait, a
   credits dialog.** Chosen (#126, #127). The course from 2026-11-21 made LAM *the* splat route (#126).
2. **Route A: bake mask's own stock head into splats bound to its triangles.** Built (#133, #134), then stopped on
   2026-11-21: the splats worked but a MakeHuman head read as CG (#126).
3. **Route B: a synthetic subject through a model whose weights permit it**, and **route C: a consented capture.** Not
   taken yet; B's successor-model survey is still open on #126.
4. **Ban LAM/VHAP imports through a suite rule (smk762/argus-ci#16).** Not chosen: the rules are mask's own, so they
   are a must-never test here (#143).

## Decision

A `lam-splat` head is made only by `lam/`'s checked pipeline: LAM's checkout runs unedited and mask's code takes over
at import time (`overrides.install()` before LAM is imported, `verify()` empty), with FLAME 2023 Open checked by
sha256, mask's own MIT `flame_core.py`, its own landmark embedding, and MediaPipe and BiRefNet in place of the
unlicensed front end; photometric tracking is refused (#127). LAM's code and weights, VHAP's fit and VGGHeads' crop
remain, credited wherever a head is shown, and never used commercially (#127; README "Splat heads").

No LAM or VHAP code is copied into the repo; `lam`/`vhap` imports stay in `lam/make_head.py` and `lam/overrides.py`
(#136, #143). Carried by CI's `lam` job (`tests/test_lam.py`: the preflight's refusals, `flame_core` against a
synthetic FLAME, `overrides.verify()`), `make_head.py`'s run-time refusals, and two `must_never` scans of every
tracked file (#143; moving to `INVARIANTS.md` in #226).

## Consequences

- Good: a head from a cleared portrait can be `synthetic` and shown, credited, as `splat-01` to `splat-04` are on the
  demo (#126, #129, #162, #164; README "Splat heads").
- Bad: LAM's non-commercial weights keep these heads to the demo and personal use (#126).
- Bad: a one-portrait head smears past about 20° of yaw and has no mouth interior; the viewer limits turns and caps the
  jaw (#126, #154; `docs/splat-heads.md`).

## When to revisit

When a successor model, full-head or with commercially usable weights, passes the gate on its code, weights and any
parametric head model it depends on (#126, step 7 and route B).

## Sources

- smk762/argus-mask#66 (LAM heads as faces; `personal`, never cleared).
- smk762/argus-mask#126 (the epic: licences, routes, the course from 2026-11-21).
- smk762/argus-mask#127 (83e3988; the pipeline with every research-only part replaced).
- smk762/argus-mask#133 and #134 (route A), #129, #162 and #164 (cleared splat heads on the demo), #154 (turn limits).
- smk762/argus-mask#136 and #143 (4cd88d2; the CI checks).
- smk762/argus-mask#226 (moves the must-never rows to `INVARIANTS.md`).
- README "Splat heads"; `lam/README.md`; `docs/splat-heads.md`.
