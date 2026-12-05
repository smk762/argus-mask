---
status: proposed
date: 2026-11-10
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [provenance, faces, voices, policy]
---

# 0005. Every face carries provenance, in two tiers: `personal` is served but never cleared; only cleared faces are shown or shipped

## Context and problem

Mask's first plan allowed only stock or synthetic faces, and its rule read "no real person's face" (`spec.md`
"Decisions already made", fb954e3; #19). That was stricter than intended: the photoreal routes may need captures of
real, consenting people (#19). It also said nothing about what people put on their own screens at home, where a
cartoon, a film character or a face from a character LoRA is lawful (#57). The repo, its tests and its demo still need
a guarantee that nothing uncleared is in them.

## Decision drivers

- The intended rule is "no real person's face *without consent*"; consent is about served faces, not fixtures (#19).
- Mask is self-hosted: private use is the user's business, within the law (#57; README "Personal and cleared").
- What argus-darkroom refuses must not become acceptable because it is a face (#57).

## Considered options

1. **Two tiers.** `personal` for private use, needing only a `source`; `stock`, `synthetic` and `consented` are
   `cleared` and need proof (#57).
2. **A blanket likeness rule** ("no real person's face"). The rule as first written; replaced because it was stricter
   than intended (#19, #57).

## Decision

A face with no provenance is not served (`spec.md` "Faces", fb954e3). `Provenance.kind` is `personal`, `stock`,
`synthetic` or `consented`, and `cleared` is derived from the kind, never set (#57):

- `personal`: served, never cleared; needs only a `source`. It is `inspect`'s default (#57).
- `stock` and `synthetic` need a licence; `consented` needs the subject and the release's sha256, and a consent record
  ([ADR-0007](0007-a-consented-likeness-is-used-only-while-its-record-covers-it.md)) (#57, #82).
- A face from a character LoRA is `personal`, not `synthetic` (`CLAUDE.md` "Conventions & gotchas"); a guided portrait
  whose darkroom record names a LoRA can never come out `synthetic`, and a restyle never raises a kind (#163, #178).
- `curated` is refused until it is defined (`spec.md` "Faces"; #19).
- Only cleared faces and voices go in the repo, its fixtures and examples, demos, published recordings or anything
  commercial (#57; README "Personal and cleared"). Personal use is not gated on copyright or likeness (`CLAUDE.md`).
- Voices mirror faces (#19, #57).

Carried by `test_faces::test_a_face_without_provenance_is_refused`, `::test_a_curated_face_is_refused`,
`::test_a_personal_face_needs_only_its_source_and_is_never_cleared`, and
`must_never::test_every_face_the_repo_ships_is_cleared` (#130, #178; moving to `INVARIANTS.md` in #226).

## Consequences

- Good: a person can use any lawful face privately, while the repo, tests and demo provably hold only cleared ones.
- Good: a LAM head from a cleared portrait could become `synthetic` once its pipeline was cleared (#126, #127).
- Bad: `personal` relies on the user's word about what is lawful; needs only a `source`, and mask "records what it is"
  (#57; README "Personal and cleared").

## When to revisit

Not recorded. `curated` waits on a definition of what a curated face must prove (`spec.md` "Faces"; #19).

## Sources

- fb954e3, `spec.md` "Decisions already made" and "Faces".
- smk762/argus-mask#19 (the policy issue: "no real person's face without consent").
- smk762/argus-mask#57 (13d33bf; the two tiers, `cleared` derived, `inspect`'s default).
- smk762/argus-mask#82 (consented faces), #126 and #127 (cleared LAM heads), #163 and #178 (LoRA and restyle rules).
- smk762/argus-mask#130 (the must-never table); smk762/argus-mask#226 (moves it to `INVARIANTS.md`).
- README "Faces" and "Personal and cleared"; `CLAUDE.md` "Conventions & gotchas" ("Two tiers of faces").
