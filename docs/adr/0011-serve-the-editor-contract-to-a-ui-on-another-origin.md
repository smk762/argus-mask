---
status: proposed
date: 2026-12-29
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [editor, security, viewer, boundaries]
---

# 0011. Let a UI on another origin use the editor: listed origins, a token for changes, viewer modules served by the editor

## Context and problem

The editor's API needs a host with Blender, Docker and Playwright, while its pages are static and could be served
elsewhere or live in a repo of their own (#216, #377). Three things tied them together: only the editor's own origin
could write (#378), the previews imported the viewer's modules from the same server (#379), and nothing said whether a
separate UI repo would cover the suite or mask alone (#377).

## Decision drivers

- [ADR-0003](0003-no-auth-reaching-the-port-is-access-guard-origins.md): reaching the port is access. Another origin's
  page runs in a browser that can reach the port, so its origin alone should not be enough to write (#378).
- An `<img>`, `<audio>` or model load cannot send an `Authorization` header.
- [ADR-0004](0004-the-viewer-is-static-with-libraries-vendored-unchanged.md): the viewer has no build step.
- A preview must draw a face as the screens do, so the two must not run different copies of the viewer (#379).

## Considered options

1. **The editor serves its viewer modules under `/viewer/`, with a checked list of what they export** (#379).
2. A versioned JS package of the viewer modules (#379). Rejected: it adds a build and a registry to a viewer that has
   neither, and a UI could then draw with a version its editor does not have.

For the repo's scope, #377 names two: the suite (mask, echo's voices, darkroom), or mask alone.

## Decision

- **A dedicated UI repo covers mask alone.** argus-studio shows how the packages work together (combined workflows);
  every other demo UI features its own package (smk762 on #403).
- `ARGUS_MASK_EDITOR_UI_ORIGINS` lists the origins that may use the editor. Never `*`.
- `ARGUS_MASK_EDITOR_TOKEN`, checked by cortex's `api_token` on the whole app, is needed for every change once set.
  Unset, an editor on loopback lets only same-origin requests (its own pages and local scripts with no `Origin`) write
  and refuses every cross-origin write — both listed UI origins and any unlisted foreign origin — while validating
  `Host` against loopback and `ARGUS_MASK_TRUSTED_HOSTS` to block DNS rebinding; an editor on any other address refuses
  every change (the suite's rule: argus-ci's `admin-fail-open`). Reads are open.
- The viewer's modules are served under `/viewer/`; `viewer/modules.json` is the contract, with its own version.
- `ARGUS_MASK_EDITOR_PAGES=0` serves the API without pages; `argus-mask editor-ui` writes the pages as a static site.

Carried by `tests/test_editor_ui.py`, which walks every write route, and compares `modules.json` with the modules. This
narrows ADR-0003 for the editor only; the server is unchanged.

## Consequences

- Good: a UI elsewhere needs a list of origins, a token and one address, and copies no viewer code.
- Good: an editor on loopback with no new settings behaves as before.
- Bad: an editor bound to a LAN address refuses changes after the update until it has a token.
- Bad: reads stay open to anyone who can reach the port, portraits and voice clips included.
- Bad: previews in a separate UI need the editor up, as the API does.

## When to revisit

If the editor has to be reachable from a network that is not trusted: reads would then need a login too.

## Sources

- smk762/argus-mask#216, #377, #378 and #379.
- argus-cortex `SUITE.md` (argus-studio's row); smk762/argus-mask#403 (the scope of a UI repo).
