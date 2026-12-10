# Changelog

## 0.2.0 — 2026-12-10

First public release. The plugin has been running as the seat behind a personal
agent on macOS since 2026-12-03; this release makes it installable by anyone
with a Talvan account.

- A supervised linked seat: one outbound long-poll, a 25 s heartbeat, one real
  Hermes turn per wake, and the answer posted back as a step.
- Personal-agent gate: with `personal_agent: true`, a wake from anyone but the
  owner runs nothing, is queued in `plugin-data/…/pending/`, and is answered
  with one honest line. Fails closed when no owner is configured.
- Release gate for non-owner asks (`release_mode`): `refuse` (default) or
  `draft`; `release()` decides send / summarise / hold / deflect from the
  labels a reply declares in `<!-- drew_on: … -->`; never-release classes are
  a code constant that no grant can widen.
- Standing grants per asker (`grants.json`), expiring by date.
- `hermes talvan ask` starts a run from this machine; `hermes talvan drafts`
  lists replies held for the owner; `hermes talvan events` shows the seat's
  own record; `hermes talvan receipt` reads a finished run back.
- Turn limits: hard ceiling 3600 s, 180 s silence stop, 600 s first-event
  allowance, 12 steps per wake, progress on every heartbeat.
- Restart, re-attach, crash and revocation handling (see the reliability table
  in the README).
- `install-boot` verifies the launchd job is running with a pid before it
  reports success; it refuses plainly on non-macOS hosts.
- Manifest declares every setting the code reads; a test keeps the manifest,
  `talvan_linked.__version__` and the repo tag in step.
- 91 tests; no network and no model required.
