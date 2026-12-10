# 0001 — One seat implementation

- Status: accepted, 2026-12-10
- Supersedes: the in-tree copy at `Talvan-App/mono/plugins/talvan-linked-seat`
- Tracking: ENG-79

## Context

The Hermes seat exists twice, and the two copies diverged in opposite
directions:

- The copy published as `Talvan-App/talvan-connect-hermes` (0.2.0) has the
  personal-agent owner gate, the ENG-51 release gate (`release_mode` refuse /
  draft, `drew_on`, grants, drafts), receipts, `ask`, and 91 tests. Its
  supervisor drives **one run at a time**.
- The copy on mono's `main` (`plugins/talvan-linked-seat`, head `d48ff9a0e`) is
  a parallel rewrite: a `Worker` per concurrent run, one long-poll each, a
  heartbeat each. It has **no** `personal_agent`, `owner_id`, `release_mode`,
  `draft_for`, `grants` or `drew_on` — the code that decides what may leave a
  personal agent does not exist there.

Deleting either copy today loses something real: one loses concurrency, the
other loses the safety boundary. Keeping both means every fix lands twice or,
more likely, once.

## Decision

1. **This repository is the only implementation.** No second in-tree copy.
2. **Port the parallel worker architecture into this repository**, with the
   gates inside the worker, so a run is gated by the same code whether it is
   alone or one of five.
3. **Release that as 0.3.0**, then **delete `plugins/talvan-linked-seat` from
   mono** in the same change, and keep the docs pointing here.
4. The supervisor lock keeps its meaning: one supervisor per machine, N workers
   inside it. Concurrency is a property of the supervisor, not a second long-poll
   race.

## Why not re-add the gates to mono's copy

The mono copy is a different supervisor with a different status model and six
test files. Re-adding the gates there would duplicate the tests that already
exist here and leave the distribution (this repo) as the stale one. The
published artifact is what users install; it must be the code with the tests.

## Consequences

- One release (0.3.0) carries a visible performance change (concurrent runs) and
  the same safety guarantees; the CHANGELOG says so in those words.
- The settings contract grows only if the worker design needs it (`max_runs`,
  maybe); it is declared in all three places in the same commit.
- Mono loses an implementation and keeps the contract document
  (`docs/ai-agents-linked-runtime.md`), which is where server-shaped changes
  belong.
- Until 0.3.0 lands, mono's copy stays as the concurrent reference and must not
  be installed by anyone; the README and mono docs point at this repository.
