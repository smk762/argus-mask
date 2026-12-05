---
status: proposed
date: 2026-11-09
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [engine, determinism, testing]
---

# 0002. A take is a pure function of its audio, driver and seed: the engine reads no clock and no unseeded random

## Context and problem

The engine turns audio into a take: a stream header, one frame per animation step (52 weights and a head rotation),
and an end (`spec.md` "Shape", fb954e3). The idle layer adds blinks, eye movement and head sway on top of the
driver's weights (`spec.md` "Flow", fb954e3). If that layer, or anything else in the engine, read the wall clock or an
unseeded random source, two runs of the same audio would give different takes, and neither a test nor a recording
could be checked against the last one.

## Decision drivers

- A take file plus its audio must replay in the viewer with no server-side model (`spec.md` "Shape", fb954e3).
- Tests compare takes byte for byte: one WAV gives the same take file sha256 on every run (`spec.md` "Testing",
  fb954e3).
- `drive` (offline) and `push` (live) must agree (fb954e3 `CLAUDE.md` "Conventions & gotchas").

## Considered options

1. **Seeded and clock-free.** The idle layer is generated from the audio and a seed, so a take replays identically
   (`spec.md` "Flow").
2. Other options: not recorded.

## Decision

The same audio, driver and seed give a byte-identical take. Nothing in the engine reads the clock or an unseeded
RNG (fb954e3 `CLAUDE.md`, "Determinism is a feature"), nor `uuid` (#130). `drive` and `push` feed the same block size
(`performance.BLOCK_MS`) so offline and live agree (fb954e3 `CLAUDE.md`). Motion that is only for the screen, such as
the lip budget and idle life added in the viewer, never reaches a take (#51: "none of it reaches takes or
recordings").

It is carried by `test_engine::test_a_clip_gives_the_same_take_every_time` and
`must_never::test_the_engine_reads_no_clock_and_no_unseeded_random`, which scans the modules `demo/docs_page.py`'s
`ENGINE` lists (#130; moving to `INVARIANTS.md` in #226). The hosted demo's committed clips are checked against the
engine at HEAD (`test_demo::test_the_committed_clips_were_made_by_the_engine_at_head`, #123).

## Consequences

- Good: a take is a test fixture and a reproducible artifact; the demo can prove its clips came from the code at HEAD
  (#123).
- Good: the same rule was carried into `record`: film grain now follows the posed frame, not the wall clock (#81,
  #91), and a real head is recorded twice and compared (#108, #109).
- Bad: the viewer's record mode is held to the same rule only partly. Its check needs a stock head and a browser, so
  it runs locally and is skipped in CI (#130; #226 keeps it as a gap in `CLAUDE.md`). Hair-fringe pixels still differed
  by one level when #108 was filed.
- Bad: any change to an `ENGINE` module re-records the demo clips (#123, #158).

## When to revisit

Not recorded.

## Sources

- fb954e3, `spec.md` "Flow", "Shape", "Testing" and "Done when (0.1)"; fb954e3 `CLAUDE.md` "Conventions & gotchas"
  ("Determinism is a feature").
- smk762/argus-mask#51 (viewer-only motion never reaches takes).
- smk762/argus-mask#81 and #91 (film grain from the frame), #108 and #109 (real heads recorded twice).
- smk762/argus-mask#123 (clips checked against the engine at HEAD), #158 (re-recorded clips).
- smk762/argus-mask#130 and #137 (the must-never rows); smk762/argus-mask#226 (moves them to `INVARIANTS.md`).
