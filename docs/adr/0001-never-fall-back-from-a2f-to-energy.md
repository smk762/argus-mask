---
status: proposed
date: 2026-11-09
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [drivers, a2f, reliability]
---

# 0001. Never fall back from the `a2f` driver to `energy`: refuse the source with the reason

## Context and problem

A driver turns 16 kHz audio into ARKit weights. Mask has two: `energy`, jaw and mouth opening from loudness on the CPU,
"visibly crude", and `a2f`, the real driver, which needs an Audio2Face service at `ARGUS_MASK_A2F_URL` (`spec.md`
"Drivers", fb954e3). When `a2f` is configured and the service is down, mask has to do something with a source that
arrives: drive the face with what it has, or refuse.

## Decision drivers

- A silent downgrade to `energy` would look like a bad model, not like a down service (`spec.md` "Drivers", fb954e3).
- The operator needs to see the outage: `/health` says the driver is down (`spec.md` "Drivers", fb954e3).

## Considered options

1. **Refuse the source with the reason.** The server still starts, `/health` reports the driver down, and no frames
   are sent (`spec.md` "Drivers").
2. **Fall back to `energy` on its own.** Rejected: a silent downgrade would look like a bad model (`spec.md`
   "Drivers").

## Decision

With `ARGUS_MASK_DRIVER=a2f` and no Audio2Face service answering, the server starts, `/health` says the driver is down,
and every source is refused with the reason; mask never sends `energy` frames in its place (`spec.md` "Drivers" and
"Testing", fb954e3). This covers every source path: the source socket, and `POST /push` and `POST /speak`, which answer
503 with the reason and never fall back (#43; README "Agent clients: HTTP push and speak"). `energy` stays a driver an
operator chooses, the default in tests and on a host with no NVIDIA GPU (`spec.md` "Drivers").

The rule is in the must-never table ("Mask falls back from `a2f` to `energy`"), enforced by
`test_push::test_a_down_driver_refuses_with_its_reason_and_never_falls_back` and
`test_server::test_a2f_down_refuses_the_source_and_sends_no_energy_frames` (#130, which built the table; #226 moves
it to `INVARIANTS.md`).

## Consequences

- Good: a face that moves is always moving under the driver the operator asked for, so a bad-looking mouth is a model
  problem and not a hidden outage.
- Bad: while Audio2Face is down, an `a2f` deployment has no face at all; the operator must switch `ARGUS_MASK_DRIVER`
  by hand to get the crude one.

## When to revisit

Not recorded.

## Sources

- fb954e3, `spec.md` "Drivers", "Testing" and "Done when (0.1)" (the rule and its reason, from the first commit).
- smk762/argus-mask#43 (`POST /push` and `POST /speak` refuse with 503, no fall-back); README "Agent clients: HTTP push
  and speak".
- smk762/argus-mask#130 and #137 (the must-never row and its tests); smk762/argus-mask#226 (moves the row to
  `INVARIANTS.md`).
