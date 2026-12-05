---
status: proposed
date: 2026-11-09
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, server, boundaries]
---

# 0003. No authentication: reaching the port is access, so every write and every socket refuses another site

## Context and problem

Mask serves a viewer to screens on a LAN: Raspberry Pi kiosks, a Mac mini, laptops and phones, through a TLS proxy
(`spec.md` "Screens and hosts", fb954e3). Those screens are browsers that log in to nothing. The same server takes
writes: a source socket that drives a face, and later `POST /push` and `POST /speak` (#43). With no login, the threat
that matters is a page from another site, open in a browser on the LAN, reaching the server through that browser.

## Decision drivers

- Any endpoint that does something is a boundary, and there is no auth by default (fb954e3 `CLAUDE.md`
  "Conventions & gotchas").
- Neither CORS nor cortex's `WriteGuard` covers a WebSocket (`spec.md` "Shape", fb954e3).
- Under DNS rebinding another site's page sends its own name as both `Origin` and `Host`, so a same-host name proves
  nothing (#135, from cortex 0.6's `cross_site_refuse`; README "Serving the LAN").

## Considered options

1. **No auth; bind localhost by default; guard writes and sockets by origin.** Chosen in the first build plan
   (`spec.md` "What it does not do", "Shape").
2. Authentication on the server: not recorded as considered. TLS is left to a proxy on the LAN, not built in
   (`spec.md` "What already exists").

## Decision

- The server binds localhost by default; serving the LAN is an explicit `--host` (`spec.md` "What it does not do").
- State-changing routes sit behind cortex's `WriteGuard` (origin, read-only); a caller-supplied path is fenced under a
  configured root; the server takes ids, never paths (`spec.md` "Shape"; fb954e3 `CLAUDE.md`).
- Each socket applies the same origin rule by hand, through `cross_site()` in `server/app.py`: no `Origin`, a
  configured origin (`ARGUS_MASK_CORS_ORIGINS`), or the server's own host. Opening a source socket is a write
  (`spec.md` "Shape").
- The server's own host counts only when it is an IP address, `localhost` or a name in `ARGUS_MASK_TRUSTED_HOSTS`,
  shared by the server and the editor (#135).

Carried by `must_never::test_every_socket_refuses_another_site` and `::test_every_write_refuses_another_site`, which
walk every route of both apps so a new one is caught, and
`test_server::test_a_screen_served_by_name_needs_the_name_trusted` (#130, #135; moving to `INVARIANTS.md` in #226).

## Consequences

- Good: a page from another site cannot drive a face or write, even from a browser on the LAN.
- Good: the CLI and agents, which send no `Origin`, need nothing (README "Serving the LAN").
- Bad: anyone who can reach the port without a browser has access; that is what "reaching the port is access" means
  (README "Serving the LAN").
- Bad: the DNS-rebinding fix needed action on deploy: a screen opened by host name is refused until the name is listed
  (#135).

## When to revisit

Not recorded.

## Sources

- fb954e3, `spec.md` "What already exists", "Screens and hosts", "What it does not do" and "Shape"; fb954e3
  `CLAUDE.md` "Conventions & gotchas".
- smk762/argus-mask#43 (`POST /push`, `POST /speak` behind the same guard).
- smk762/argus-mask#135 (cortex 0.6 `cross_site_refuse`, `ARGUS_MASK_TRUSTED_HOSTS`).
- smk762/argus-mask#130 and #137 (the must-never rows); smk762/argus-mask#226 (moves them to `INVARIANTS.md`).
- README "Serving the LAN".
