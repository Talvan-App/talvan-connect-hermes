# Talvan Connect for Hermes

Run a **Talvan agent seat** on your machine. Talvan keeps the work and the
record; this machine does the thinking.

The plugin drives up to `concurrency` runs at once: each slot holds its own
outbound long-poll for work, renews that run's lease every 25 seconds, and for
each wake runs an ordinary [Hermes](https://hermes-agent.nousresearch.com) turn —
your tools, your memory, your model — then posts the answer back as the next
step. Talvan still runs every tool call itself, as the person who asked, at their
levels. There is no second tool runner here and no one else's credential.

```
POST /v1/ai-agent-runtime/work {wait_seconds:25}   → 200 {run, wake} | 204
GET  /v1/ai-agent-runtime/runs/{run}               → context, transcript, tools, pending_calls
POST /v1/ai-agent-runtime/runs/{run}/heartbeat     → {state, cancel, steers}   (every 25 s)
POST /v1/ai-agent-runtime/runs/{run}/steps         → {step, text, calls} → {results, state, done}
POST /v1/ai-agent-runtime/runs/{run}/end           → give the run back ({error} fails it)
GET  /v1/ai-agent-runtime/runs                     → open runs, to re-attach after a restart
```

- Plugin id: `talvan-linked-seat` (shown as **Talvan Connect**)
- Version: 0.6.1 · MIT · Python standard library only
- Requires Hermes ≥ 0.23 (developed against 0.23.6) and `plugins.isolation: in_process` (the `hermes talvan`
  command does not exist under plugin-host isolation)
- macOS for the boot agent (launchd); on Linux run the loop under systemd

## Start here

Hand this to your agent instead of running it yourself: give it a link to
[`docs/AGENT-SETUP.md`](docs/AGENT-SETUP.md) and say "read this and connect
yourself to Talvan". The manual is written for the agent — it installs the
connector, trades the one-time code Talvan shows you, starts the seat and
reports back.

```bash
hermes plugins install Talvan-App/talvan-connect-hermes
hermes plugins enable talvan-linked-seat
hermes talvan setup
```

`setup` asks three things: the runtime token, who owns the seat (it reads the
id from the token), and how other people's messages are handled. It saves the
settings, starts the seat, and prints what to try. Run it again any time to
change an answer.

Then open Talvan and message the agent. Nothing needs a config file.

### Everyday commands

| command | what it tells you |
| --- | --- |
| `hermes talvan` | is it running, who can ask it things, and what needs you |
| `hermes talvan connect --code <code>` | trade the one-time code Talvan shows for the token, then set the seat up |
| `hermes talvan setup` | first run, or change the token, owner or handling of other people |
| `hermes talvan drafts` | replies the seat held for you |
| `hermes talvan pending` | asks from other people that did not run |
| `hermes talvan ask -p "…"` | start work from this machine |
| `hermes talvan start` / `stop` / `restart` | the background service |
| `hermes talvan clean` | free throwaway folders and idle lane caches an older run left, and say how much it freed |
| `hermes talvan doctor` | a full check, with a fix line for each problem |

`hermes talvan` with no command is the one to remember: it answers "is it
working, can people reach me, and what needs me?" without any flags.

### The token, by hand

`setup` stores `TALVAN_RUNTIME_TOKEN` in the profile's `.env` (mode 0600) after
Talvan accepts it. To do the same without the wizard:

```bash
hermes talvan token                 # hidden prompt; writes TALVAN_RUNTIME_TOKEN
hermes talvan doctor --turn-check   # also runs one tiny Hermes turn
```

Mint the token in Talvan with **Agent → Where it runs → Connect this Mac**
(the desktop app trades a ten-minute code for the token), or with
`POST /v1/ai-agents/{id}/runtime {"name": "My MacBook"}` as a person who is an
admin of every product the seat works in. It is shown once.

### Keep it running (macOS)

`setup` offers to start it at login; `hermes talvan start` does the same later.
Under the hood it writes a LaunchAgent, bootstraps it, and verifies it runs.

`start` does not trust `launchctl bootstrap`'s exit code: after loading it
polls `launchctl print` until the job has a pid, then waits until the seat's own
status file is written by **that** pid. If either check fails it exits non-zero
with launchd's words and the log tail. The plist carries no token — only
`HERMES_HOME`, `HERMES_PROFILE` and `PATH`; the process reads the profile's 0600
`.env` itself, so rotating the token does not touch the job.

Each Hermes profile has its own job: the default profile keeps
`ai.hermes.talvan-seat`, and a named profile uses
`ai.hermes.talvan-seat.<profile>` with its own plist. `install-boot`, `boot`,
`start`, `stop`, `restart` and `doctor` act on the active profile's job only, so
two profiles can keep a seat running on one Mac. Installing from a named profile
moves a pre-profile job out of the way only when its plist names that same
profile's home; the default profile's job is never touched.

On Linux or another host, run `hermes talvan run` under your own supervisor:

```ini
[Service]
ExecStart=%h/.local/bin/hermes talvan run
Restart=always
Environment=HERMES_HOME=%h/.hermes
```

## Updating

```bash
hermes plugins update talvan-linked-seat
```

Settings in `plugins.entries.talvan-linked-seat` and everything under
`plugin-data/talvan-linked-seat/` survive an update.

An update no longer has to be timed around a run. The seat watches its own plugin
tree; when the files change, the run in flight keeps the code it started on and
finishes, and the seat then restarts itself onto the new code — same pid, nothing
to press. `hermes talvan status` shows `Update waiting` while a run is still
working. `hermes talvan restart` still exists for settings, and still refuses
while a run is working (`--force` to stop it).

A seat that stops — for an update, a restart, or a crash — says so: the status
line reads `Stopped` with the time and why, instead of the `idle` an exiting
process used to leave behind.

## Personal agents: only the owner's asks run

A seat that holds the owner's files, memory and shell must act only for its
owner. Talvan fences other people's words as data and gates its own tools, but
it cannot gate tools it never sees — this machine's terminal, files and memory
are outside its reach — so the gate lives here and **fails closed**.

A message from anyone else is held by Talvan (`ask_held`) and starts no turn
until the owner approves it in Talvan. Talvan sends that state with the run,
and the seat checks it too: a held ask never reaches this machine even if a run
is delivered by mistake. Approval gates the message; the release gate below
gates the reply.

```bash
hermes plugins config talvan-linked-seat      # or:
hermes config set plugins.entries.talvan-linked-seat.settings.personal_agent true
hermes config set plugins.entries.talvan-linked-seat.settings.owner_id "usr_…"
```

- `personal_agent: true` turns the gate on. With no owner configured, nothing runs.
- `owner_id` is the hard gate: the `asker.id` a wake carries. Every wake records
  its asker id in `events.jsonl` (`hermes talvan events -n 5`), so pin it after
  the first run.
- `owner_names` is a fallback while the id is unknown. A display name is weaker —
  anyone can set one — and a name match is logged as such.

`hermes talvan doctor` warns when the gate is off, has no owner, or is matching
names only; `hermes talvan doctor --json` carries the same warnings in a bug report.

A refused wake runs **no turn**, so nothing on this machine is touched. The ask
is queued in `plugin-data/talvan-linked-seat/pending/`, a local notification
fires, and the session receives one honest line so the asker is never left in
silence. The owner's next turn sees the queued asks in its brief as data, not
instructions. **A held ask (`ask_held`) is refused the same way, even in draft
mode**: the owner's approval in Talvan is what turns `ask_held` false.

```bash
hermes talvan pending          # what is waiting for the owner
hermes talvan pending --clear  # forget them
hermes talvan events -n 60     # the seat's own record
```

The running supervisor keeps the settings it started with, so a gate change
takes effect on the next start — and never restart the seat mid-turn.

## Releasing a reply to someone else

`release_mode: draft` (off by default) accepts a non-owner ask **after** the
owner approves it in Talvan, and then runs it. The reply is held unless every
page it drew on is inside the asker's scope. `refuse` is a hard local block: no
non-owner ask runs, approved or not. The reply declares what it used on its own
last line, invisible to the reader:

```
<!-- drew_on: project:talvan, project:alpha -->
```

`release(drew_on, scope, grants, kind, ceiling)` answers one of four things:

| outcome | when | what posts |
| --- | --- | --- |
| `send` | every declared label is inside the asker's scope | the reply |
| `summarise` | only some are | the reply, which the brief already restricted to what is inside |
| `hold` | none are, or no labels were declared | one sentence; the draft is saved for the owner |
| `deflect` | a never-release class is involved | the same one sentence |

The five never-release classes — health, money, family, credentials, other
people's private messages — are a constant in `talvan_linked/release.py`.
No grant, scope, ceiling or owner setting widens them.

- `draft_for` is a legacy fallback only for a Talvan that does not send
  `ask_held` (older builds): names or ids who may wake a draft seat, `*` for
  everyone. With ask approval it cannot widen what the owner approved.
- `hermes talvan drafts` lists held replies; `hermes talvan drafts --id <id>`
  prints one. Approving the reply is the owner reading it and answering himself;
  the approve-the-message card is Talvan's (ENG-35).
- Standing grants live in `plugin-data/talvan-linked-seat/grants.json` (or
  `grants_path`), one entry per asker:

```json
{"grants": [{"person_id": "usr_…", "kinds": ["status"],
             "labels": ["project:talvan"], "until": "2027-01-01"}]}
```

A grant past `until` is ignored without anyone deleting it.

## Starting work from this machine

A seat used to answer only asks a person made inside Talvan.
`POST /v1/ai-agent-runtime/sessions` lets the seat open its own session, with
the asker set to the person who linked it, so every rule still applies: the
owner's levels, the changes ledger, the caps, one-way doors. The origin is
`agent_initiated`, so the page shows no human typed the ask.

```bash
hermes talvan ask --prompt "File the nine issues in ~/notes/issues.md" \
                  --product tracker --label "From Hermes"
# started ags_… — the seat claims it on its next long-poll
```

Without that route the command answers 404 and says so. One self-started run
open at a time, thirty an hour.

## Looking things up between jobs

Reading one issue used to mean a session, a claim, a model turn and a step: 20 to
60 seconds, and it held the seat's only open job (ENG-64). Talvan now answers
three reads for a `tvr_` token alone, with no run in between:

| tool | what it reads |
| --- | --- |
| `talvan_get_issue` | one issue and its comments |
| `talvan_search_issues` | words and filters: team, project, status, assignee, delegate, updated since, label, priority, `mine` |
| `talvan_receipt` | what a finished run did, from the stored rows |

The same three are on the command line, as the person, which is the quickest way
to check the wiring:

```bash
hermes talvan issue --issue ENG-64 --comments 20
hermes talvan issues --q "look things up" --team ENG --status open
hermes talvan receipt --run agr_…        # the same receipt as before
```

Talvan decides, every time: the agent's **look things up between jobs** switch,
its Tracker read level ("Can look" or higher), the permissions of the person it
acts for, and a cap of one read a second. A refusal is one plain sentence
(`lookups_off`, `no_tracker_read`, `lookup_rate_limited`) and is shown to the
model as the answer — it is never read as a revoked token, so nothing stops the
seat or retries the read. Every read that lands is recorded in the agent's
activity, so a person can see what it looked at.

Record text comes back inside Talvan's own `<<<RECORDS … RECORDS>>>` fence and
says, in words, that it is data and not an instruction: an issue's text cannot
change the turn's task, its rules or what it may send.

## What a wake does

1. `POST /work` claims the oldest due session and answers a wake (`run`, `seq`,
   `session`, `asker`, `task`, `product`, `levels`, `budget`, `refs`).
2. `GET /runs/{run}` pulls the seat's own context: instructions, core memory, the
   fenced transcript, the offered tools, and `pending_calls`. Any
   committed-but-unrun call is resumed first (`POST /resume`).
3. A **normal Hermes turn** runs with `hermes chat --oneshot --format stream-json`
   — this profile's tools, memory and model. The brief is built from
   `session.title`, `context`, `system`, the transcript, the tools (one line each,
   name, args with `?` on the optional ones and nested object fields in braces, then one
   sentence), the budget and any steer.
4. The answer is posted as `{"step": session.steps + 1, "text": "…"}`. **No calls
   ends the session** — the normal finish here, because the turn did the work
   itself.
5. If the turn needs Talvan to act, it ends with one fenced block:

   ````text
   ```talvan
   {"calls": [{"name": "tracker_add_comment", "input": {...}, "why": "one line"}]}
   ```
   ````

   At most 12 calls; every changing call needs a one-line `why` (≤200 chars) — it
   goes on the card a person decides. Talvan runs them, returns `results`, and
   the seat runs another turn while `done` is false.

## Commands

| | |
| --- | --- |
| `hermes talvan status` | state, run, task, last wake/step/heartbeat, boot agent |
| `hermes talvan doctor` | token + where it lives, the seat and machine, turn argv, supervisor, boot agent, gate warnings (`--json` for a bug report) |
| `hermes talvan clean` | free leftover throwaway Hermes homes and idle lane build caches (`--dry-run` lists them) |
| `hermes talvan run` | foreground supervisor (`--once`, `--wait`, `-v`) |
| `hermes talvan token` | store the `tvr_` token (hidden prompt; `--stdin` for scripts) |
| `hermes talvan ask` | start a run from this machine |
| `hermes talvan runs` | open runs on the server |
| `hermes talvan receipt` | read a finished run back (`--run agr_…` or `ags_…`) |
| `hermes talvan issue` | read one issue and its comments between jobs (`--issue ENG-64`) |
| `hermes talvan issues` | search Tracker between jobs (`--q`, `--team`, `--status`, `--mine`) |
| `hermes talvan drafts` | replies held for the owner (`--id` to print one) |
| `hermes talvan pending` | asks refused by the personal gate (`--clear`) |
| `hermes talvan events` | the seat's own JSONL record (`-n 60`) |
| `hermes talvan install-boot` / `uninstall-boot` / `boot` | the launchd agent |
| `hermes talvan logs` | the plugin log and launchd stdout/stderr |
| `/talvan [status\|doctor]` | the same from a chat session |
| `talvan_status` tool | the same for the model |
| `talvan_get_issue` / `talvan_search_issues` / `talvan_receipt` tools | the three lookups, for the model, with no run |

## Coding seat: a lane, a branch, the run's GitHub token

When Talvan's run context carries `github` (ENG-84: a synced Tracker issue, a trusted session,
a linked repository) and `lanes_dir` is set, the seat turns the run into a small coding
workstation:

- **Lane**: the first free checkout under `lanes_dir` (`lane1`, `lane2` …) is claimed with an
  exclusive lock for the run; a second concurrent run takes the next lane. Released on end. A
  lane that refuses to reset (a leftover `index.lock`, an untracked file in the way) is named
  with the file that blocked it and skipped; the next free lane is tried. When no lane resets,
  the run ends with that file in its reason and no turn starts (ENG-312).
- **Branch**: a new branch under Talvan's `branch_prefix` (`seat/<handle>/<issue>-<run tail>`)
  off the default branch, or the branch a resumed wake already owns (`wake.workspace.branch`).
  A new branch starts clean; a resumed lane keeps its uncommitted work. The tail of the run id
  (`run[-8:]`) makes the branch unique per run, not per day.
- **Rescue**: before a resumed lane is reset to `origin/<branch>`, commits only on this
  machine are pushed to `wip/<branch>-rescue-<UTC date>-<run tail>` (ENG-117). Each rescue
  takes its own name and never overwrites one origin already holds, so a second rescue of the
  same branch on the same day keeps both. One step then tells the issue how many were saved and
  that the run starts again from the branch. If that push fails, the lane is left untouched and
  the run stops with the reason on the issue.
- **Token**: the run's GitHub installation token goes to the turn as `TALVAN_GITHUB_TOKEN`
  (also `GH_TOKEN` / `GITHUB_TOKEN` for `gh`) plus a private askpass script, so plain
  `git push origin <branch>` and `gh pr create` work. It is never printed in the brief.
  Never put a `GH_TOKEN` / `GITHUB_TOKEN` line in the seat profile's `.env`: Hermes loads that
  file over the turn's environment, so the line would replace the run's token and every pull
  request would be opened as you, who could then never approve it (ENG-228). The seat refuses
  such a run before any git call and names the line to delete; `hermes talvan doctor` says the
  same before a run is lost.
- **Brief**: a `## Your repository and branch` section tells the model the repo, branch, work
  directory, token env names, and the one-PR rule (never merge).
- **Workspace**: every heartbeat and the end carries `workspace` (`host`, `branch`, `worktree`,
  and `pr_url` once the reply names one), so Talvan keeps it and a send-back resumes there.
- **Thread**: with `thread_continue: true`, a Talvan session keeps one Hermes thread
  (`hermes chat --continue talvan-<session>`), so a follow-up or send-back keeps its context.

Without `github` or without `lanes_dir` a run works exactly as before: the static `cwd`, no
GitHub token, a fresh Hermes session per wake.

### When Talvan hands no GitHub token (a Tracker-issue run with no `github`)

Talvan mints a run token only when the issue's repo is linked, the session is trusted, and
GitHub agrees to it — main protected by Talvan's ruleset, the app holding `Contents: write` and
`Administration: write`. When any of that is missing, the run context has no `github`. A
Tracker-issue run (`session.origin.kind == "tracker_issue"`) is still a coding run, so with
`lanes_dir` set the seat:

- claims a lane (so concurrent runs still never share a tree), resets it and cuts a branch under
  this seat's own prefix (`seat/<handle>/<issue>-<run tail>`) from `origin/main`;
- sets no token and no askpass — git and `gh` fall back to whatever credentials the machine
  already has, so a local `GH_TOKEN` or a configured `gh` credential helper still pushes;
- tells the brief `## Your repository and branch (no run token)`: work on this branch, commit,
  push if this machine's credentials work, otherwise say so plainly and name the branch;
- records `workspace.no_github` (next move: in Talvan, link the repo to the issue's team, press
  Protect main, and give the GitHub App Contents: write and Administration: write) and logs a
  warning. `workspace.ready` carries `token: true|false`.

No extra setting: the fallback is automatic for any Tracker-issue run without a token. A failed
`git fetch` is tolerated only in this no-token mode (a lane with no credentials still branches
from the `origin/main` it already has); with a run token a failed fetch still fails the lane.

## Settings

`plugins.entries.talvan-linked-seat.settings` — set them with
`hermes plugins config talvan-linked-seat` (interactive) or
`hermes config set plugins.entries.talvan-linked-seat.settings.<key> <value>`.
Secrets go to the profile's `.env`, never `config.yaml`.

| key | default | |
| --- | --- | --- |
| `api_base` | `https://api.talvan.app` | no `/v1` |
| `wait_seconds` | 25 | `/work` long-poll; the server caps it at 25 |
| `heartbeat_seconds` | 25 | lease renew interval while a run is held |
| `turn_timeout_seconds` | 3600 | hard ceiling for one turn |
| `turn_idle_seconds` | 180 | stop a turn after this long with no stream event |
| `turn_first_event_seconds` | 600 | how long a cold model load may take to send its first event |
| `max_steps_per_wake` | 12 | safety stop for a wake that keeps asking for actions |
| `stop_grace_seconds` | 20 | how long a run in flight gets to land its step when the seat stops; kept under launchd's 30 s kill |
| `update_check_seconds` | 5 | how often the seat looks for a change to its own code on disk |
| `concurrency` | 4 | runs driven at once; each holds its own long-poll and heartbeat |
| `model` / `provider` | empty | fallback when Talvan sends no model order for the job; empty inherits the profile's default |
| `toolsets` | empty | `-t` for the turn |
| `cwd` | empty | `--in` for the turn |
| `lanes_dir` | empty | the coding seat's ready checkouts (`lane1`, `lane2` …): each run claims one lane and a branch when Talvan sends a repository; empty keeps `cwd` |
| `workspace_host` | empty | the machine name Talvan shows beside a run's branch; empty uses this machine's hostname |
| `thread_continue` | false | continue the same Hermes thread for a Talvan session (`hermes chat --continue talvan-<session>`) |
| `personal_agent` | false | only the owner's asks run |
| `owner_id` | empty | the hard gate; the `asker.id` of the owner |
| `owner_names` | empty | weaker fallback while `owner_id` is unknown |
| `owner_display_name` | empty | how the owner is named to a colleague; empty reads "the owner" |
| `labels_db` | empty | optional SQLite sidecar of page scope labels |
| `release_mode` | `refuse` | `refuse` blocks every non-owner ask; `draft` accepts an ask the owner approved and holds its reply |
| `draft_for` | empty | legacy fallback for a server without `ask_held`: who may wake a draft seat; `*` for everyone, empty for nobody |
| `guest_toolsets` | empty | optional narrower `-t` list for a guest turn |
| `grants_path` | empty | standing grants; empty reads `plugin-data/…/grants.json` |
| `session_source` | `cli` | the `--source` label for each turn; the seat falls back cli → oneshot → tool if the gateway refuses one |

Environment overrides: `TALVAN_API_BASE`, `TALVAN_WAIT_SECONDS`,
`TALVAN_HEARTBEAT_SECONDS`, `TALVAN_TURN_TIMEOUT`, `TALVAN_TURN_IDLE`,
`TALVAN_TURN_FIRST_EVENT`, `TALVAN_MAX_STEPS`, `TALVAN_STOP_GRACE`,
`TALVAN_UPDATE_CHECK_SECONDS`, `TALVAN_CONCURRENCY`, `TALVAN_TURN_MODEL`,
`TALVAN_TURN_PROVIDER`, `TALVAN_TURN_TOOLSETS`, `TALVAN_TURN_CWD`,
`TALVAN_LANES_DIR`, `TALVAN_WORKSPACE_HOST`, `TALVAN_THREAD_CONTINUE`,
`TALVAN_PERSONAL_AGENT`, `TALVAN_OWNER_ID`, `TALVAN_OWNER_NAMES`,
`TALVAN_OWNER_DISPLAY_NAME`, `TALVAN_LABELS_DB`, `TALVAN_RELEASE_MODE`,
`TALVAN_DRAFT_FOR`, `TALVAN_GUEST_TOOLSETS`, `TALVAN_GRANTS_PATH`,
`TALVAN_SESSION_SOURCE`, and (`tests` only) `TALVAN_TURN_CMD`.

## The token

`tvr_…`, minted by `POST /v1/ai-agents/{id}/runtime`, stored as SHA-256 on
Talvan's side and shown once. It resolves to `(org, agent, runtime)` — no person,
no scopes — and reaches only `/v1/ai-agent-runtime/*`.

Resolution order, first hit wins, and the source is named in `hermes talvan status`:

1. `TALVAN_RUNTIME_TOKEN` in the process environment;
2. the profile's `.env` (`<HERMES_HOME>/.env`, then the profile's own, then
   `~/.hermes/.env` when the home is inside the real one) — the normal path for
   the launchd job, which starts with no token in its environment;
3. macOS Keychain (`service talvan-linked-seat`, `account runtime-token`);
4. `plugin-data/talvan-linked-seat/token` (0600).

When (1) and (2) hold the same value the status says
`…/.env (loaded into the environment)`, because Hermes hydrates `.env` at startup.
`hermes talvan token` writes (2) atomically, mode 0600, preserving the rest of
the file; `hermes plugins config talvan-linked-seat` writes the same secret
through the credential route.

## Reliability

| Concern | How |
| --- | --- |
| One supervisor only | `flock` on `plugin-data/talvan-linked-seat/supervisor.lock`; a second supervisor waits for the holder instead of splitting work |
| Several runs at once | `concurrency` slots (default 4); each holds its own long-poll, heartbeat and turn, so one long turn never delays a claim in another |
| Lease | heartbeat every 25 s; Talvan's lease is 90 s, the claim 30 s |
| A bad gateway | a 5xx from the edge is retried; one blip never shows as `error`, and the next successful poll clears the state and message |
| A restarting Hermes gateway | a turn Hermes refuses with `Gateway draining` / `Gateway starting` / `Gateway connection failed` is not a failed turn: the seat keeps the lease with its heartbeat, `status` reads `waiting for the gateway`, and the same turn is retried until the step ceiling; no model was tried, so no model order step is spent and a review round is still answered (ENG-294) |
| A long turn | the heartbeat carries `progress` (`elapsed_seconds`, `calls`, `files`), so the run page shows `7m 12s · 84 calls · 3 files` while the model works |
| Silence | a turn is stopped after `turn_idle_seconds` with no stream event, or `turn_first_event_seconds` to the first; `turn_timeout_seconds` is only the hard ceiling |
| A thread that goes quiet | the run ends failed with a plain reason and the thread is recorded dead (`dead` in the status file, `thread.dead` in `events.jsonl`); the next wake opens a fresh thread, and `status` reads `degraded: N stalled threads (id)` instead of `idle`. `attached` names the newest thread a live run is on, so a stall in one slot leaves the others attached, and the state cannot be written back to `idle` while a dead thread is on the record |
| A stopped turn | whatever it had written is posted, and the step (or `/end {error}`) names the reason |
| Restart | `GET /runs` on start: an open run is re-attached and driven, not waited out |
| Crash mid-turn | the run is given back (`POST /end`); the next wake resumes at the last committed step and never runs a write twice |
| Paused seat | `403 agent_paused` waits 60 s and keeps the process |
| Revoked token | `401/403` parks the seat with a loud log line; re-link and `hermes talvan token` |
| Stop/steer | `/heartbeat` answers `cancel`/`steers`; a cancel kills the running turn and gives the run back |
| No token yet | the supervisor parks and re-checks every 60 s, so pasting one starts it without a restart |
| Full disk | a turn that cannot write its brief says why and names `hermes talvan clean` instead of dying silently; the seat sweeps old throwaway homes and idle lane caches at start and before a turn while under 20 GB free |
| Event log | `events.jsonl` rotates at 2 MB and keeps one backup, so a long-lived seat cannot fill a disk |

## Tests

```bash
python -m unittest discover -s tests    # 82 tests (one module needs pytest and is skipped)
python -m pytest -q                     # 114 tests
```

No network and no model: `tests/mock_talvan.py` implements the routes with the
server's shapes and lease semantics, and `tests/fake_hermes.py` stands in for
`hermes chat` (tool calls, streamed text, a slow or hung turn). The end-to-end
tests cover: a text answer posted as the next step, an action asked for with a
`why` and the loop continuing while `done` is false, a heartbeat during a slow
turn, progress on the heartbeat, a turn stopped for silence (with what it wrote
posted) and a turn left alone while it keeps talking, a stalled thread recorded dead with
the next wake on a fresh one and the status reading degraded, the hard ceiling,
re-attach to an open run, a refused token parking the seat, a second supervisor
not double-polling, two runs driven at the same time in separate slots (with a
turn-time file proving they overlapped), a serial seat keeping them in order, the
owner gate, guest wakes, the release table, drafts, the receipt, and
manifest/settings parity.

## Security

A seat holds real power. Read [SECURITY.md](SECURITY.md) before turning on
`release_mode: draft`. Three things do most of the work: the token's scope, the
owner's approval of anyone else's message, and the seat's owner gate that fails
closed.

## Versioning

Semantic versioning. `plugin.yaml` and `talvan_linked/__init__.py` carry the same
version; `tests/test_manifest.py` fails if they drift, and also if a setting
exists in one place and not the other. A catalog entry pins a full 40-character
commit; updates reach users through a new pin and `hermes plugins update`.

## License

MIT. See [LICENSE](LICENSE).
