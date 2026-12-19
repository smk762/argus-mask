---
status: proposed
date: 2026-11-10
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [consent, faces, voices, policy]
---

# 0007. A consented face or voice is used only while its consent record covers it now, for this use; revoking stops it in mask at once

## Context and problem

The rule became "no real person's face without consent" (#19), and the `consented` kind needs a subject and the
sha256 of a signed release ([ADR-0005](0005-two-tiers-of-faces-personal-and-cleared.md)). A release can be scoped
(face, voice, which deliveries, which uses), can expire and can be revoked, and a cloned voice can impersonate someone
where nobody can see them: on a phone call or to a bank's voice check (#26). Holding the release's hash proves it was
signed, not that it covers this use today.

## Decision drivers

- A stock model release or a voice actor's contract does not cover a digital double saying new things (#26).
- A voice is a likeness of its own, not an extra to the face (#26).
- On revocation, assets stop being served and are deleted, including every clone on every TTS service (#26).
- Output is always labelled as an AI avatar of a real, consenting person (#26).
- Curator checks the same record at export, so faces and voices should follow one rule (#26, #84).

## Considered options

1. **A consent record checked at every use.** Hashes only; a pure check for a use at a time (#26, #82).
2. **Historical public-domain figures** as the real-person route. Rejected: "too narrow a window to be worth it" (#26).
3. **The release's hash alone** (the `consented` provenance before #82). Not enough on its own: it does not say
   whether the release covers this use now (#19, #26).

## Decision

- A `ConsentRecord` holds hashes only (the release, reference images and recordings), never documents, media or ID;
  the record type and `consent_valid` / `consent_matches` are argus-cortex's `argus_cortex.consent`, and mask keeps
  the store, revocation and enforcement (#82, #83, #84).
- `FaceStore` serves a consented face only while its record covers `avatar`; `record` asks for `video`; the Voices
  page makes a consented voice only for a covered delivery; `say`, `POST /speak`, Broadcast and Try refuse a voice the
  record no longer covers before any text goes to TTS (#82; `docs/consent.md` "Where the record is enforced").
- Record dates are read as UTC days, as cortex reads them (`utc_today()`, #84).
- A revocation is always recorded and enforced, even for a release that says it cannot be revoked (#82, #84). It
  marks the record first, deletes each voice from its TTS service by the service's own id, and trashes the voices and
  faces; a down service leaves that voice refused and outstanding until a retry or a re-run succeeds (#82, #217, #243). Revoking stops
  every use mask makes at once. It does not stop a use that reaches a TTS service directly: the clone stays there,
  reported as outstanding, until that service confirms the delete. Closing that gap is the revoking person's: the
  editor retries while it runs, and otherwise they re-run `argus-mask consent revoke`.
- No route serves a consent record, only verdicts; the disclosure label is fixed text from `models.py`, shown on every
  screen whatever `?hud` or kiosk say (#82; `CLAUDE.md` "Conventions & gotchas").

Carried by the `test_consent` and `must_never` rows of the must-never table (#130, #217; moving to `INVARIANTS.md` in
#226).

## Consequences

- Good: a lapsed or revoked release stops a face and a voice everywhere mask checks, at once (#82).
- Bad: a voice is checked only on the machine whose Voices page made it; a clone made on a TTS service directly is
  unknown; `record` alone checks the face, not the voice; recordings already made are not tracked (#82;
  `docs/consent.md` "Where the record is enforced", "Revoking").
- Bad: until a TTS service confirms the delete, the clone is still on it, usable by anything that reaches that
  service directly (the phone-call and voice-check risk above). Mask refuses it, shows it as outstanding, and the
  editor retries the delete while it runs (#243); a mask with no editor running relies on the person re-running
  `argus-mask consent revoke` (`docs/consent.md` "Revoking").
- Bad: what the fields mean is changed in cortex and mask together (#83, #84; `CLAUDE.md` "Layout").

## When to revisit

Not recorded.

## Sources

- smk762/argus-mask#19 (the policy), #26 (the release, capture protocols and record; options considered).
- smk762/argus-mask#82 (9380532; the record, enforcement, revocation, disclosure).
- smk762/argus-mask#83 and #84 (3957acc; onto `argus_cortex.consent`, UTC days, cortex's matching rule).
- smk762/argus-mask#217 (voices revoked by the service's id).
- smk762/argus-mask#130 (the must-never table); smk762/argus-mask#226 (moves it to `INVARIANTS.md`).
- `docs/consent.md` "Where the record is enforced" and "Revoking"; `docs/likeness-release.md`.
