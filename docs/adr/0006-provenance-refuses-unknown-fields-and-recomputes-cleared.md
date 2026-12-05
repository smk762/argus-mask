---
status: proposed
date: 2026-11-12
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [provenance, schema, validation]
---

# 0006. A provenance record refuses unknown fields and a blank source, and `cleared` is recomputed, never believed

## Context and problem

`Provenance` decides whether a face is served and whether it is cleared
([ADR-0005](0005-two-tiers-of-faces-personal-and-cleared.md)). When smk762/argus-cortex#35 moved a copy of it into cortex,
review found three ways a record could say less than it seemed to, each left to mask because mask owns what the fields
mean (#64):

1. Unknown fields were dropped in silence, and the docs said "licence" while the field was `license`: a `licence=`
   was lost, or a stock face failed "states its licence" although one was given (#64).
2. A `source` of only whitespace was accepted, so a record meant to say where a likeness came from could say nothing
   (#64).
3. The committed schema listed the derived `cleared` as required, so a client building input types from it would
   send a value that is ignored (#64).

## Decision drivers

- `extra="forbid"` alone would also reject the `cleared` every dumped record carries, so a record could not be read
  back (#64).
- A blank source breaks only stored records that have one; none existed (#74).
- Mask and cortex must agree on the record (#64).

## Considered options

For each problem, from #64:

1. Unknown fields: **(a) forbid them, dropping `cleared` before validating** and **(b) read `licence` as `license`**,
   both chosen; (c) keep the behaviour and fix the error message, not chosen.
2. Blank `source`: **refuse it after stripping**, chosen. No alternative recorded.
3. `cleared` in the schema: (a) commit a validation-mode schema too, not chosen; **(b) mark it `readOnly`**, chosen;
   (c) keep and document, not chosen.

The sources record the choice, not why (a)+(b) and (b) won over the others.

## Decision

`Provenance` in `models.py` uses `extra="forbid"`. The derived `cleared` (and in mask `disclosure`) is dropped before
validation, so a dumped record reads back, and `cleared` is recomputed from the kind, never believed. `licence` is read
as `license`; both given with different values is refused. A whitespace-only `source` is refused like a missing one.
The committed wire schema marks `cleared` `readOnly: true` and says `additionalProperties: false` (#64, #74, e3a913f).
cortex's `provenance.py` does the same, and is frozen (#64).

## Consequences

- Good: a typo is an error (`provenance.liscense: Extra inputs are not permitted`), not a silently dropped licence
  (#74).
- Good: a record cannot claim to be cleared; a client that sets `cleared` changes nothing (#74).
- Bad: a stored record with an extra field or a blank source stops loading; none existed when this landed (#74).

## When to revisit

Not recorded.

## Sources

- smk762/argus-mask#64 (the three problems, their options, and the decision comment of 2026-11-15).
- smk762/argus-mask#74 (e3a913f; mask's side).
- smk762/argus-cortex#35 (the review that raised them).
