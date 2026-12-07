---
status: proposed
date: 2026-11-15
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [gpu, leases, a2f, argus-iris]
---

# 0008. Lease the GPU work mask asks of others; a live Audio2Face stream holds its lease in the background, from the broker alone

## Context and problem

Mask's own process uses no GPU: the driver runs in the Audio2Face service and rendering in the browser (`spec.md`
"GPU", fb954e3). The first plan took no lease at all: "A live face that stalls for minutes behind a captioning job is
worse than no face", and `/health` reported free VRAM so the operator could see contention (`spec.md` "GPU").

argus-iris then became the suite's GPU broker, deciding whether a GPU job may start, on which node and what must be
unloaded first (#125; [cortex ADR-0004](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0004-share-the-gpu-through-one-lease-contract.md)).
For it to keep room for Audio2Face during a broadcast, mask has to tell it, without bringing back the stall the first
plan refused.

## Decision drivers

- A slow or absent broker must never delay a mouth (#135).
- cortex's local fallback (`ARGUS_GPU_BROKER_FALLBACK=lease`) is a host-wide lock, and a broadcast would hold it for
  hours (#135; README "GPU leases (argus-iris)").
- Audio2Face during a broadcast is `realtime` and never preempted (#125).

## Considered options

1. **No lease** (`spec.md` "GPU", fb954e3). Replaced by #125/#135 once the broker existed.
2. **Hold `a2f-live` in the background, broker only.** Chosen (#135).
3. **Wait for the lease, or use the env's fallback, like any other job.** Rejected for the live stream: the local
   lease is a host-wide lock a broadcast would hold for hours, and waiting would delay the mouth (#135).

## Decision

- Any a2f stream (the source socket, `/push`, `/speak`, Broadcast) holds an `a2f-live` lease (`realtime`, not
  preemptible) from its start to its end through `gpu.hold`: asked without waiting; given up if still queued when the
  stream ends; broker errors logged, not raised; sent only to the broker, with no fallback (`live_coordinator()`)
  (#135, #193). The `energy` driver takes none (#135).
- GPU work that may wait does wait: `voice-make` around a TTS service making a voice, with the env's fallback (#135),
  and `lam-head` around the LAM pipeline alone, never around darkroom, which leases for itself (#163, #182).
- Every lease kind is declared in `gpu-tenant.yaml`, validated by cortex's `TenantManifest`; `a2f` is a pinned
  container resident (#135). The server registers it with iris at startup and signs off on shutdown; the editor never
  registers, or its shutdown would sign the server off (#193).

Carried by `test_gpu_tenant::test_a_held_lease_never_delays_the_work_and_is_released_after_it`,
`::test_the_live_lease_goes_only_to_the_broker_with_no_fallback` and
`::test_the_manifest_validates_and_agrees_with_the_leases_mask_takes` (#135; must-never table, moving to
`INVARIANTS.md` in #226).

## Consequences

- Good: iris knows Audio2Face is live and resident before the first stream, and nothing waits on it (#193).
- Bad: on a host with no broker a live stream takes no lease; only voice making can share the GPU through the host
  lock (README "GPU leases (argus-iris)").
- Bad: the broker must be able to reach a2f's published port to health-check it; compose publishes it on loopback by
  default (#193). Two topologies are supported:
  - **Broker on the a2f host** (the default): it reaches `127.0.0.1:8110`, and nothing more is published.
  - **Broker on another host**: set `A2F_PUBLISH` (compose) to an address that host can reach, a private or VPN
    address firewalled to it, never `0.0.0.0`: a2f has no auth (`a2f/README.md` "Configuration").
  A broker on another host with the loopback default cannot health-check a2f, so it never treats the resident as
  ready. Saying so loudly is the broker's job: mask cannot see whether iris reaches a2f.

## When to revisit

Not recorded.

## Sources

- fb954e3, `spec.md` "GPU" (the first plan: no lease).
- smk762/argus-mask#125 (use the broker; `realtime` a2f), #135 (e386f4f; `gpu.hold`, broker only, `voice-make`,
  `gpu-tenant.yaml`), #193 (3178d18; registration at startup, `live_coordinator()`).
- smk762/argus-mask#163 and #182 (`lam-head` only around the pipeline).
- smk762/argus-mask#226 (moves the must-never rows to `INVARIANTS.md`).
- README "GPU leases (argus-iris)"; cortex ADR-0004.
