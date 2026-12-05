---
status: proposed
date: 2026-11-22
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [editor, guided-heads, validation]
---

# 0010. A guided head's build record derives every step's status, and only an advisory can be overruled

## Context and problem

The guided head builder takes a portrait and its provenance and gives back a checked talking splat head, through
steps: source, portrait checks, the LAM build, evals, pick, scene and save (#163). Each step validates what it was given,
so a bad source or a bad head is caught where it happens, with its reason, instead of on a screen later (#163). If any
route could write a step's result directly, one forgetful route would let a refused portrait reach a two-minute GPU
build, or a face be saved past a refusal.

## Decision drivers

- Every rule in the flow was "found the hard way": a LoRA puts someone else's face in, FLUX paints signatures, a bare
  hairline gives out at about 12° of yaw (#163).
- A head must be made again from its record, with complete provenance (#163, #166).
- Re-running a check that comes out the same must not throw away a build (#179).

## Considered options

1. **The record keeps its own rules.** A step's status is derived from its checks and the digests of the results it ran
   on, never stored, so no route has to remember them (#179).
2. **A stored status per step**, the six statuses #166 listed. #179 kept the statuses as verdicts but derived them
   instead of storing them; why is not recorded beyond "so that no route has to remember them" (#179).

## Decision

`editor/guided.py` keeps `<assets>/.guided/<id>/build.json` (a dot-directory, so a half-made face is never listed),
written whole and renamed into place (#166, #179). `STEPS` is the flow and what each step needs (#179).

- A step's result is added only through `GuidedStore.put`, which refuses it while a step it needs is missing, refused,
  failed, not checked, stale, or carries an advisory nobody overruled (#179).
- Status is derived, never stored. A result goes stale by itself when an earlier one it ran on changes (#179).
- Only an advisory, or a check that could not run and is not required, can be overruled, through `overrule`; the record
  keeps what, why and when. A record on disk that overrules a refusal is refused on load (#166, #179).
- A required check that could not run (a service down, an unset URL) is `not_checked` and blocks; it never counts as
  passed (#185, #178).
- A save writes the face with its `build.json` and never replaces a face the editor did not make (#176, #178).

Carried by the `test_guided`, `test_guided_save` and `test_portrait` rows of the must-never table (#178, #195;
moving to `INVARIANTS.md` in #226).

## Consequences

- Good: a refusal cannot be bypassed by calling a later step's route, and an unchanged re-run keeps the build (#179).
- Good: the record is the head's provenance and recipe (#163).
- Bad: a check that depends on another service (curator, OCR) blocks the build whenever that service is down (#185).

## When to revisit

Not recorded.

## Sources

- smk762/argus-mask#163 (the epic and its measured rules), #166 (the build record).
- smk762/argus-mask#179 (19ce20f; the record's own rules, derived status, `failed`).
- smk762/argus-mask#185 (portrait checks; `not_checked` blocks), #176 and #192 (save), #178 and #195 (the must-never
  rows).
- smk762/argus-mask#226 (moves the rows to `INVARIANTS.md`).
