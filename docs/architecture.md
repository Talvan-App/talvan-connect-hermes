# Architecture

This plugin is a **seat**: Talvan holds the work, the tools and the record; the
machine holds the model and the files. Everything below follows from that split.

## One wake

```
Talvan                         this machine
  │  POST /work (long-poll 25 s)
  │────────────────────────────────▶ claim the oldest due session
  │◀──────────────────────────────── {run, session, asker, task, budget}
  │  GET /runs/{run}
  │────────────────────────────────▶ context, transcript, tools, models, routes, pending_calls
  │                                  resume any committed-but-unrun call
  │                                  build the brief, walk `routes.order` with `hermes --usage-file … chat --oneshot`
  │  POST /runs/{run}/heartbeat      (every 25 s: lease, cancel, steers, progress)
  │────────────────────────────────▶
  │  POST /runs/{run}/steps          answer text + optional declared calls + usage + route
  │────────────────────────────────▶ Talvan runs the calls, returns results
  │◀──────────────────────────────── done? results? next tools?
  │  POST /runs/{run}/end            only to fail or give the run back
  │────────────────────────────────▶
```

A turn with no declared calls ends the session: the turn did the work itself.
Declared calls are how the model asks Talvan to act (`tracker_create_issue`,
`send_*`, …); every call that changes something carries a one-line `why`, which
is what a person sees on the approval card.

## Reads with no wake

A turn does not always need a job to read the record. Three routes answer for the
`tvr_` token alone — `GET /tracker/issues`, `GET /tracker/issues/{issue}` and
`GET /runs/{run}/receipt` — and the plugin offers them as the `talvan_get_issue`,
`talvan_search_issues` and `talvan_receipt` tools, and as `hermes talvan issue`,
`issues` and `receipt` (ENG-64). Talvan gates each one (the agent's switch, its
read level, the person's permissions, one read a second) and records it in the
agent's activity. A gate saying no is a `Blocked` error carrying one sentence:
`protocol.py` keeps it apart from `Refused` so a closed switch is never read as a
revoked token. Record text reaches the model inside `<<<RECORDS … RECORDS>>>`
with the closing marker escaped, so no issue's text can end the fence and pass
itself off as the seat's own words.

## Modules

| module | responsibility | why it is separate |
| --- | --- | --- |
| `config.py` | `DEFAULTS`, env overrides, `Settings` | one place a setting is born; the manifest and README are checked against it |
| `protocol.py` | the HTTP client and error classes | the server contract in one file, no retries hidden in call sites |
| `supervisor.py` | `Status`, `Heartbeat`, `Seat`, the slot pool | the only place that decides what runs and when |
| `hermes_turn.py` | spawn `hermes --usage-file … chat`, parse its stream and ledger | the turn is a subprocess with timers, not a library call; its failure modes are its own |
| `workspace.py` | the coding seat's lane pool, branch cut and GitHub token env | git and the filesystem are the only state outside Talvan; one module owns them |
| `disk.py` | free old throwaway homes and idle lane caches; the full-disk message | housekeeping outside Talvan; the seat sweeps at start and before a turn, and `hermes talvan clean` does it by hand (ENG-287) |
| `thinking.py` | model order from `models`/`routes`, failure classification, step `usage`/`route` reports | pure translation between Talvan's agent-page order, Hermes' usage ledger and what a step reports |
| `prompt.py` | build the brief, parse the answer | the prompt is the product surface the model sees; tests pin its phrases |
| `notes.py` | check calls before posting: Talvan's note shape (port of `tracker/words.rs`) and the one-line why | a refusal costs a step and a turn; asking before posting costs neither the step nor the record |
| `release.py` | the disclosure decision (`send`/`summarise`/`hold`/`deflect`) | a pure function, deliberately small, shared by the seat and the brief |
| `secrets.py` | token resolution and redaction | one order, one place to audit |
| `boot.py` | per-profile launchd job | macOS-only packaging, must not leak into the loop |
| `update.py` | the fingerprint of the plugin tree, and the watcher that reports a change once no run is in flight | an update is somebody else's job; when the seat starts running it is this file's (ENG-105) |
| `guide.py` | the status panel and the words setup uses | the human screen is pinned by tests, separate from argv parsing |
| `cli.py` / `tool.py` | `hermes talvan …`, `/talvan`, `talvan_status` | operator surface; read-only except `setup`, `start`, `stop`, `restart`, `run`, `token`, `ask`, `clean` |

## State on disk

All of it lives under `plugin-data/talvan-linked-seat/`:

| path | what it is | lifetime |
| --- | --- | --- |
| `status.json` | pid, run, task, counters, last error | rewritten on every event; read by `status` |
| `events.jsonl` | the seat's own record (`run.claimed`, `turn.finished`, `release.decided`, …) | append-only; `events -n` |
| `pending/` | asks refused by the owner gate | until `pending --clear` |
| `drafts/` | replies held for the owner | until the owner reads them |
| `grants.json` | standing grants per asker | owner-edited |
| `token` | last-resort token file (0600) | only when no env, `.env` or Keychain |
| `supervisor.lock` | `flock` guard | one supervisor |

Nothing here is a source of truth for the work. If the machine burns down, the
session history is still in Talvan; this directory only explains what this seat
did.

## The three boundaries

1. **Token scope.** `tvr_…` resolves to one runtime and reaches only
   `/v1/ai-agent-runtime/*`. It is not a person's session and carries no scopes.
2. **Owner approval of the ask.** Talvan holds a message from anyone but the
   owner (`ask_held`) and starts no run until the owner approves it there
   (ENG-35). The seat checks the flag too: a held wake runs no turn.
3. **Owner gate.** With `personal_agent: true`, a wake whose `asker.id` is not
   `owner_id` runs **no turn**; the ask is queued and the session gets one line.
   No owner configured means nothing runs. This is the boundary that protects
   the machine's terminal, files and memory, which Talvan cannot see.
4. **Release gate.** With `release_mode: draft`, an ask the owner approved may
   run, but a reply is only posted if every scope label it declares in
   `<!-- drew_on: … -->` is inside the asker's scope. Five never-release classes
   are a constant in code; no grant widens them.

The first three are cheap to test and are the reason the plugin's tests exist.

## The contract

`docs/ai-agents-linked-runtime.md` in `Talvan-App/mono` is the wire contract; the
plugin is one implementation of it (the Rust `talvan-agent` is the other). When
the server changes a shape, the change lands there first, then here:
`protocol.py` and `tests/mock_talvan.py` move together, and the mock is the
executable version of the contract.

There is no version negotiation. The client tolerates missing optional fields
and treats unknown result shapes as opaque; a change that needs more than that
is a MINOR release with a `requires_hermes`-style note in the CHANGELOG.

## Concurrency

`concurrency` (default 4) is the number of slots. A slot is one run, one thread and one
heartbeat; the poll loop only claims a wake when a slot is free, so the seat never takes
more work than it can drive. Claims are serialised in the poll loop (one `/work` at a
time); the turns are not. Each run's owner gate, release gate and draft live inside its
own thread, so a guest ask is gated identically whether one run or four are live.

`--once` is one claim: it drives whatever a previous process left open, then at most one
wake, and exits.

## One implementation (ENG-79)

0.2.0 was serial and carried the owner and release gates. A second copy in Talvan's
monorepo had a parallel worker pool and no gates. Neither could be deleted while the other
had something it lacked. 0.3.0 merged them here: the parallel slots above, with the gates
inside each run. The mono copy is deleted in the same change; mono keeps the wire contract
(`docs/ai-agents-linked-runtime.md`). The decision and its consequences are recorded in
[`docs/decisions/0001-one-seat-implementation.md`](decisions/0001-one-seat-implementation.md).

## Failure handling, by symptom

| symptom | where it is handled |
| --- | --- |
| model fails while an order has a next model | `supervisor.think` moves to the next model in `routes.order` and reports which model was left and why in `route` (and `note` when more than one) |
| turn silent for 180 s / no first event in 600 s | `hermes_turn.py` kills the child and names the thread it was on; the thread is dead, not slow, so `supervisor.think` never hands it to the next model. `Status.mark_dead` records it (`dead`: id, time, reason), drops it from the run's `active.thread` and repoints `attached` at a live thread (or none), the run ends failed with a plain reason, and the next wake opens a fresh thread. `Status.set` settles `state` from the facts, so a resumed pause cannot write `idle` over a degraded pool; `status` reads `degraded: N stalled threads` until the seat restarts (ENG-128) |
| turn over the hard ceiling | `turn_timeout_seconds` |
| gateway restarting or unreachable when a turn starts | `hermes_turn.gateway_unavailable` recognises Hermes' `Gateway draining: update_paused`, `Gateway starting`, `Gateway connection failed` and sibling errors. `supervisor.Seat._run_turn_when_gateway_ready` waits with the heartbeat keeping the lease, shows `waiting for the gateway` in the status file and `status` panel, and tries the same turn again until the step ceiling. No model was called, so no model is blamed, the order does not move, and a review round is answered after the restart instead of being spent (ENG-294) |
| gateway restart mid-turn | the run is given back; the next wake re-attaches and resumes at the last committed step |
| second supervisor starts | `flock` makes it wait; `status` shows the holder |
| two runs at once | each thread owns its status entry and heartbeat; `status` lists `active` runs |
| token revoked | `protocol` classifies 401/403, the seat parks loudly instead of spinning |
| seat paused in Talvan | `403 agent_paused`, wait 60 s, keep the process |
| crash | `GET /runs` on start re-attaches open runs |
| the plugin's own code changes on disk, mid-run | `update.UpdateWatcher` records it as pending; the run keeps the modules it loaded and finishes; `Seat._restart_for_update` re-execs onto the new code when nothing is in flight (ENG-105) |
| a stop (signal, restart, update) with a run in flight | `Seat._drain_workers` gives it `stop_grace_seconds` to land its step, then cancels it; `Seat._end_stopped` gives the run back with a plain reason so it never reads as answered (ENG-105) |
| the process is gone (killed, crashed) | `supervisor.effective_status` reads `stopped` with the time and why, never the `idle` the dead process left behind |
| a reply that must not leave | `release.py`, `gate_release`, drafts |

## What is deliberately absent

- No runtime dependencies. The plugin runs inside someone else's Hermes process.
- No telemetry, no network update check, no second network destination.
- No self-updater. Users move forward through `hermes plugins update` and the
  catalog pin. The seat does notice its own tree changing and restarts onto it once
  nothing is in flight (`update.py`), but it never fetches or installs anything.
- No background threads beyond the heartbeat, the turn's own process and the update
  watcher.
