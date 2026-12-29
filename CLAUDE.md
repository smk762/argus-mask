# CLAUDE.md — argus-mask

This file holds only what no check catches. Rules a check enforces are in [INVARIANTS.md](INVARIANTS.md): a failing
test there names its row. How a module works is in its docstring. Human-facing usage is in [README.md](README.md).

## What this is

A talking face for the Argus suite: audio in, facial animation frames out, rendered in a browser on any screen on the LAN

Shared code — the target taxonomy, wire-schema versioning, and the local/remote model contract — lives in **argus-cortex**; import it rather than re-implementing.

## Argus suite
<!-- argus-suite: keep this block; argus-ci checks for it -->
This repo is part of the Argus suite. The suite map below lists every sibling and what it owns; check it before
building something a sibling may already do. **On every release, update this repo's row and capabilities in
argus-cortex's SUITE.md** (a PR to argus-cortex in the same release).

@../argus-core/SUITE.md

Not checked out? Read https://github.com/smk762/argus-cortex/blob/main/SUITE.md

## Must never happen (gaps)

Rules no check fully covers yet. Give a rule a check, then move its row to INVARIANTS.md.

| Must never happen | Enforced by |
|---|---|
| The viewer reads `Math.random` or the clock in record mode | **Partial**: `test_record::test_a_real_head_records_the_same_twice`, local only (needs `assets/stock-01` and a browser; skipped in CI). Run it after touching `look.js` or the viewer |
| The disclosure label is hidden on screen by `?hud` or kiosk | **Partial**: the source's shape in CI (`must_never::test_the_disclosure_label_never_depends_on_the_hud_or_kiosk_switches`, INVARIANTS.md); the label as drawn only by `must_never::test_a_consented_face_is_labelled_with_the_hud_off`, local only (needs a browser: the record extra). Run it after touching the viewer's HUD or kiosk |
| A write route's answer to a real request carries a consent record | **Partial**: `must_never::test_no_route_serves_a_consent_record` sends each write route an empty body (the refusal must not carry it), not a body each route accepts. Check by hand after a write route starts answering with a face's consent |

## Layout

`src/argus_mask/`: the engine is pydantic, numpy, soxr and cortex; the CLI, server and editor are extras, imported
lazily. `models.py` is the API surface (the wire contract). `server/app.py`'s `perform()` is the one source path.
`demo/docs_page.py`'s `ENGINE` lists the modules a take depends on. `editor/` is a separate optional process.
`a2f/`, `lam/`, `bake/` and `demo/` are not part of the package. CI lints `demo/` with the package, runs
`ruff check` (not format) on the other three, and tests only `lam/`'s pure-Python parts. Read `a2f/README.md` before
building (about 25 GB of Docker disk) and `lam/README.md` for licences per part. The live editor runs under its systemd
user unit (`deploy/`), not by hand. `tests/helpers.py` builds every
fixture in code.

## Commands

`make install`, `make test`, `make lint` (pinned ruff), `make format`, `make schema`, `make env-example` (after changing `declared.py`), `make docs` (after a CLI change), `make demo`. One test: `uv run --no-sync pytest tests/test_x.py::test_name -q`.

## Conventions & gotchas

- **`src/` layout, `py.typed`, Pydantic v2, `structlog`.** Ruff line-length 120; `make lint` before committing.
- **Any endpoint that does something is a boundary.** There is no auth by default: reaching the port is host access. State-changing routes sit behind `WriteGuard` (origin, read-only); fence any caller-supplied path under a configured root.
- **WebSockets are outside `WriteGuard` and CORS.** Each socket calls `cross_site()` (the same `cross_site_refuse` predicate) by hand; `tests/test_must_never.py::test_every_socket_refuses_another_site` walks every registered WebSocket route to catch any route that omits it.
- **Two tiers of faces** (README § Personal and cleared): `personal` is served but never cleared; `stock`, `synthetic` and `consented` are cleared. Don't gate personal use on copyright or likeness. Keep `synthetic` honest: a face from a character LoRA is `personal`. The floor is the law: what argus-darkroom refuses is not a face here either. Voices mirror this.
- **The disclosure label** (`Provenance.disclosure`, `StreamHeader.disclosure`) is fixed text from `models.py`, never a field anyone sets.
- **The viewer has little automated test.** After touching `viewer/`, run the server, `argus-mask push` a WAV and watch a browser; `window.__mask` exposes what is drawn. Lip shaping and idle life live in the viewer, never in takes. The look finds parts by name (`head`, `eyes`, `hair`, `wetline`): a recipe change that renames them silently loses skin, catch-lights or soft hair.
- **Splat heads have renderer traps**: read [docs/splat-heads.md](docs/splat-heads.md) before touching `viewer/splat.js`.
- **`editor/lam_build.py`'s tests use stand-in scripts**: after changing it, run a real build (`lam/README.md`).
- **`lam/`**: the tracker's landmarks and `landmarks/embedding.json` come from the same `ibug68` map: change one, re-measure the other.
- **The demo's `vendor/dh/` is vendored**: don't edit it (`pages.yml` runs `sync-shared.mjs --check`). That workflow deploys `dev`'s HEAD with full history (the version and the drift check need it).
- Template-managed files (`Makefile`, `Dockerfile`, workflows) have local edits; `copier update` will ask about them.

## Branches

`dev` is the default branch and the base for every PR. Cut feature branches from `origin/dev` and bring them up to date by merging `origin/dev`, never `main`. Never push work to `main` or open a PR against it, except the release PR from `dev`: `main` must never be ahead of `dev`, with one exception. A release fast-forwards `main` to a `dev` commit that passed CI (`git push origin origin/dev:main`), then tags it. If `main` is protected, the release is a reviewed PR from `dev` into `main`, and merging it leaves a merge commit on `main` alone. That merge commit is the one exception to the rule: it leaves `main` one commit ahead of `dev` with an identical tree. Leave it there and don't merge `main` back into `dev`. Anything else on `main` that `dev` lacks is a mistake (`git diff origin/dev origin/main` must be empty). Once `main` carries such a commit it can't be fast-forwarded, so later releases are PRs too.

## CI / release

CI runs via the shared [`argus-ci`](https://github.com/smk762/argus-ci) reusable workflow. Release publishes to PyPI (OIDC trusted publishing) + GHCR on `v*` tags. Run `copier update` to pull template (CI/release/tooling) changes.
