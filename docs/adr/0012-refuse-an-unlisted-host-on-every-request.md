---
status: proposed
date: 2027-01-01
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, server, dns-rebinding]
---

# 0012. Refuse an unlisted Host on every request, and trust mask's own service names

## Context and problem

Mask's write guards check the unsafe methods only, and its reads need no token. A page loaded from a DNS name rebound
to mask's address is same-origin with it, so it could read `/faces`, every face's model and, on the editor, recordings
and builds.

argus-cortex has `HostGuard` for this (its ADR-0016). On its own it accepts an IP address, `localhost` and listed
names. argus-scout reaches mask at `mask:8000` and argus-studio at `argus-mask`, and neither deployment lists those
names.

## Decision drivers

- Reads need the same protection as writes (argus-cortex ADR-0016).
- The suite's compose deployments must keep working when they raise mask's image.

## Considered options

1. **`HostGuard`, trusting `ARGUS_MASK_TRUSTED_HOSTS` plus `mask` and `argus-mask`.** Chosen; argus-puppet does the
   same (its ADR-0014).
2. **`HostGuard` with the listed names only.** Rejected: argus-studio would get `403` until it was configured.

## Decision

The apps add `HostGuard` with the configured trusted hosts and `OWN_HOSTS`. The two built-in names are trusted for the
`Host` check only, not by `cross_site_refuse`. `install_guards` adds it, so the editor has it too. It checks HTTP
only: both sockets already refuse a page whose `Origin` host is not listed (ADR 0003), and a browser always sends
`Origin` when it opens one.

## Consequences

- Good: a rebound public name reads nothing. A single-label name has no public DNS record to rebind.
- Bad: a caller that uses another name (a machine name, a proxy's name, `host.docker.internal`, a generated container
  name) gets `403` until it is listed. The release note says so.
- Bad: a local resolver can answer for `mask` or `argus-mask`, and both are trusted outside a container network too.

## When to revisit

When cortex's `HostGuard` learns a service's own peer name by itself.

## Sources

- argus-cortex#447; argus-cortex ADR-0016; argus-puppet ADR-0014.
- argus-scout's README; argus-studio `compose.yaml`; ADR 0003 and ADR 0011 here.
