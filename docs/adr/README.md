# Architecture decision records

argus-mask's own decisions, one per file, in the MADR format that
[cortex ADR-0001](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0001-record-architecture-decisions.md) sets
out. Suite-wide decisions live in [argus-cortex's `docs/adr/`](https://github.com/smk762/argus-cortex/tree/dev/docs/adr);
mask's records build on these:

- [cortex ADR-0002](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0002-share-code-through-cortex-and-talk-over-http.md):
  share code through argus-cortex; talk across repos over HTTP. The consent record, `WriteGuard`, the GPU client and
  the service-health model are cortex's.
- [cortex ADR-0003](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0003-paved-roads-for-dangerous-operations.md):
  one cortex helper per dangerous operation. Mask checks ids and names with `fs.safe_name` and fences paths with
  `safe_join`.
- [cortex ADR-0004](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0004-share-the-gpu-through-one-lease-contract.md):
  share the GPU through one lease contract. Mask's leases are [ADR-0008](0008-hold-the-a2f-live-lease-in-the-background-from-the-broker-alone.md).
- [cortex ADR-0005](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0005-dev-is-the-default-branch-main-only-takes-releases.md):
  `dev` is the default branch; `main` only takes releases.
- [cortex ADR-0006](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0006-ci-through-argus-ci-reusable-workflows-pinned-at-v1.md):
  CI through argus-ci's reusable workflows.
- [cortex ADR-0009](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0009-containers-read-a-root-owned-group-readable-suite-file.md):
  containers read the suite file from a root-owned, group-readable directory mount.

Start a new record from [`0000-template.md`](0000-template.md) with the next free number, and add it to this table. An
accepted ADR is never edited: a change of mind is a new ADR that supersedes it, and only the old one's `status` and
`superseded-by` change.

The records below were backfilled by an agent from `spec.md`, `CLAUDE.md`, `docs/` and merged PRs and issues (#221).
**They are drafts, `proposed` until smk762 accepts each one.** A bare `#N` in a record is smk762/argus-mask#N. A
rule's checks are cited by the PR or issue that added them, because the must-never table moves from `CLAUDE.md` to
`INVARIANTS.md` in #226.

| ADR | Title | Status | Date |
|---|---|---|---|
| [0001](0001-never-fall-back-from-a2f-to-energy.md) | Never fall back from the `a2f` driver to `energy`: refuse the source with the reason | proposed | 2026-11-09 |
| [0002](0002-a-take-is-a-pure-function-of-audio-driver-and-seed.md) | A take is a pure function of its audio, driver and seed | proposed | 2026-11-09 |
| [0003](0003-no-auth-reaching-the-port-is-access-guard-origins.md) | No authentication: reaching the port is access, so every write and socket refuses another site | proposed | 2026-11-09 |
| [0004](0004-the-viewer-is-static-with-libraries-vendored-unchanged.md) | The viewer is static ES modules with no build step; its libraries are vendored unchanged | proposed | 2026-11-09 |
| [0005](0005-two-tiers-of-faces-personal-and-cleared.md) | Every face carries provenance, in two tiers: `personal` is served but never cleared | proposed | 2026-11-10 |
| [0006](0006-provenance-refuses-unknown-fields-and-recomputes-cleared.md) | A provenance record refuses unknown fields and a blank source; `cleared` is recomputed | proposed | 2026-11-12 |
| [0007](0007-a-consented-likeness-is-used-only-while-its-record-covers-it.md) | A consented face or voice is used only while its consent record covers it now, for this use | proposed | 2026-11-10 |
| [0008](0008-hold-the-a2f-live-lease-in-the-background-from-the-broker-alone.md) | A live Audio2Face stream holds its GPU lease in the background, from the broker alone | proposed | 2026-11-15 |
| [0009](0009-make-splat-heads-only-through-lams-checked-pipeline.md) | Make splat heads only through `lam/`'s checked pipeline, with no copied LAM or VHAP code | proposed | 2026-11-16 |
| [0010](0010-a-guided-heads-build-record-derives-every-status.md) | A guided head's build record derives every step's status; only an advisory can be overruled | proposed | 2026-11-22 |
| [0011](0011-serve-the-editor-contract-to-a-ui-on-another-origin.md) | A UI on another origin may use the editor: listed origins, a token for changes, viewer modules served by the editor | proposed | 2026-12-29 |
| [0012](0012-refuse-an-unlisted-host-on-every-request.md) | Refuse an unlisted Host on every request, and trust mask's own service names | proposed | 2027-01-01 |

`0000-template.md` is cortex's template, not a decision; its link to ADR-0001 points at cortex's record.
