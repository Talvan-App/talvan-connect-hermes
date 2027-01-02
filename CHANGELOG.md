# Changelog

## 0.12.6 — 2027-01-02

Each Hermes profile gets its own launchd job, so a second profile no longer overwrites the first (ENG-315).

- **Profile job names**: the job label and plist path follow the active profile — `ai.hermes.talvan-seat.<profile>` and its own plist. The default profile keeps `ai.hermes.talvan-seat`. The fixed `LABEL` and `PLIST` constants are gone.
- **Install and state follow the profile**: `install-boot`, `uninstall-boot`, `start`, `stop`, `restart` and `boot` act on the active profile's job only. Doctor reports the job label and plist it checked.
- **Old shared job cleanup**: installing from a named profile removes the old fixed-label plist only when its `HERMES_HOME` and `HERMES_PROFILE` name that same profile; the default profile's job is never touched.
- Tests: two profiles install side by side without rewriting each other, status and doctor read the active profile's job, uninstall removes only its own job, and the old shared job is moved only for its own profile.

What to do: update, then run `hermes talvan install-boot` from a named profile that was started under the old shared job, and restart the seat when idle.

## 0.12.5 — 2027-01-02

A lane that will not reset no longer starts a turn with no lane (ENG-312).

- **The blocking file is named.** `workspace.blocked_path` reads the path out of git's own
  message (a leftover `index.lock`, or an untracked file a checkout refused to overwrite);
  `WorkspaceError` carries it as `blocker` and keeps git's stderr.
- **The next free lane is tried.** A lane that fails `prepare` is skipped and another is
  claimed; the log line and `workspace.failed` record name the lane and the blocker.
- **No lane works: the run ends failed through the failed-turn path.** Instead of `lane=None`
  and a turn with `cwd` unset, the run ends with a plain sentence naming the file and saying
  nothing ran; `workspace.no_lane` and `turn.failed` (`failure_kind=no_lane`) go on the events
  record. It ends the same way a stopped turn does, so the reason is on the seat's run record
  and a refused ending is given back again, never closed as an answer. No step is posted: no
  turn ran, and Talvan's `Not started: No lane could be reset: <file> blocked lane1…` line
  carries the reason on the run and on the issue.
- **Main's lane checks still run inside the retry.** A shadowed GitHub token refuses the run
  (ENG-228), a failed rescue push stops it (ENG-117), and a full disk ends it with the disk
  message (ENG-287) instead of trying the next lane.
- **Tests**: `tests/test_workspace_lane.py` (blocker parsing, stderr kept) and
  `tests/test_lane_reset.py` (fall-over to lane2; every lane blocked ends the wake with the
  file named and no turn; a refused ending is given back again).

## 0.12.4 — 2027-01-02

A seat's brief lists its tools one line each instead of pasting their JSON schemas (ENG-327).

- **One line per tool**: `name(arg, arg?) — one sentence`, args from the tool's schema
  properties, `?` on the optional ones, the description cut to its first sentence at 80
  characters. Nested object fields show on the same line (`issues[{issue, title?}]`,
  `brief?{found, look_at{kind, label?, url?}}`), one sentence never ends at an abbreviation
  such as `e.g.`, and a description with no sentence still renders. The 26 tools this seat's
  own wake offered were 42,720 characters of pretty JSON; one line each is 3,860, and the
  whole brief drops from 48,582 to 9,278 characters.
- **No counts in the brief**: the sentence repeating the note-shape counts (words a sentence,
  paragraph, repeats, characters) is gone; the three-part note shape and the refusal retry stay.
  Talvan's own refusal still names the counts when a note breaks the rule.

## 0.12.2 — 2027-01-02

Turn-side Tracker reads find the seat's own token when the gateway serves a named profile (ENG-293).

- **Profile-aware token resolution**: `secrets.hermes_home()` now asks Hermes'
  `get_hermes_home()` first, so `talvan_get_issue` / `talvan_search_issues` / `talvan_receipt` in a
  turn find the seat's profile `.env` (for example `~/.hermes/profiles/patch/.env`) instead of
  only the gateway's default `~/.hermes/.env`. `HERMES_SESSION_PROFILE` is used as a fallback.

## 0.12.1 — 2026-12-31

A turn that starts while the Hermes gateway is restarting waits for it and answers after the restart, instead of failing the run and spending the review round (ENG-294).

- `hermes_turn.gateway_unavailable` recognises the errors `hermes chat` gives before any session
  exists while the gateway drains a pending update or starts again (`Gateway draining:
  update_paused`, `Gateway starting`, `Gateway connection failed; no local fallback`, `Gateway
  could not start`, `Gateway inaccessible`, ...). Such a turn is `TurnError(kind="gateway")`: no
  model ran, so it is never reported as a model failure. A mid-turn `Gateway disconnected` stays
  a failure because its outcome is unknown.
- `Seat._run_turn_when_gateway_ready` waits out the gateway with its heartbeat keeping the lease
  alive, backs off between tries (5 s doubling to 30 s), and runs the same brief on the same
  model once the gateway is back. Waiting does not spend one of the three model attempts, does
  not move down Talvan's model order, and does not end the run as a model error. A stop or a
  Talvan cancel during the wait ends at once and gives the run back.
- Seat status shows the wait: `status.json` `state` and the run's `active` entry read `waiting
  for the gateway` (`hermes talvan status` prints `Running — waiting for the gateway on
  “task”.`), and setup/restart treat a waiting seat as working. Heartbeats keep the elapsed
  progress moving while the turn cannot start.
- Docs: `README.md` and `docs/architecture.md` (reliability rows). Version 0.12.1.

## 0.11.4 — 2026-12-30

Throwaway folders and old lane caches no longer fill the Studio disk until turns die (ENG-287).

- **Connect and setup tests leave nothing behind**: they no longer run the real `hermes config
  set` against a throwaway `HERMES_HOME` (which made Hermes install its default plugins, about
  750 MB, in a detached pass that outlived the test). The wizard's calls are recorded and
  asserted; each test removes its temp home when it ends, pass or fail.
- **`hermes talvan clean`** frees throwaway homes older than 30 minutes (`talvan-connect-*`,
  `talvan-setup-*`, `talvan-tpl-probe*`) that no process holds open, and lane build caches idle
  for 72 hours. It prints how much it freed and the free space after; `--dry-run` lists them.
  The seat does the same sweep at start and before a turn while under 20 GB free.
- **A full disk is never silent**: a turn that cannot write its brief, or whose git or Hermes
  fails on ENOSPC, ends failed with a plain sentence that names `hermes talvan clean`, posted as
  the failed step and on the run's ending. A turn that finished with an answer is kept even when
  its error output mentions a full disk, and a stopped turn is only called a disk error when the
  disk really is cramped.
- The sweep and the disk code live in `talvan_linked/disk.py`; tests cover the sweep rules, the
  `clean` output, and the seat's full-disk ending.

## 0.11.3 — 2026-12-30

The seat's note check now matches Talvan's fitted rule (ENG-276), so it stops refusing the reports
seats actually write.

- **Fitted limits**: an empty note, a sentence over 60 words, a paragraph over 300, a sentence of
  5 words or more written over 3 times, or a summary over 4,000 characters is refused; identifiers
  in the prose are allowed. The brief states the new numbers before the first try.
- **An empty note is caught before posting**: a comment or finish with no summary is flagged as
  the empty note Talvan refuses; clearing an issue's description is not a note and is left alone.
- **Same counts as the server**: `notes.count` returns words, sentence, paragraph, repeats and
  characters, pinned to the same totals for the 14 captured reports.

What to do: update, then restart the seat when it is idle.

## 0.11.2 — 2026-12-28

A resumed lane that holds commits only on this machine saves them before it starts again (ENG-117).

- **Rescue before reset**: when a resumed wake resets the lane to `origin/<branch>`, commits
  that origin does not have are first pushed to `wip/<branch>-rescue-<UTC date>-<run tail>`, so
  work a failed run left behind is never dropped silently. The workspace record carries
  `rescue: {commits, branch}`.
- **One line on the issue**: the run posts one step with a `tracker_comment_issue` call saying
  how many local commits were saved and that it starts from the branch; branch names go in
  `details`, so the note passes Talvan's word rule.
- **Refused rescue push stops**: if the push fails (no token, no network) the lane is left
  untouched, the run stops with the reason, and the issue is told the same way.
- **One name per rescue**: the rescue name carries the tail of the rescuing run, and a name
  origin already holds is never overwritten (the next name is tried, up to four). Before this
  the name carried only the date, so a second rescue of the same branch on the same day met the
  first rescue's name, the push was refused as non-fast-forward, and every retry failed the same
  way until the date rolled over.
- Branch names already end in the run id's tail (`branch_name` uses `run[-8:]`), so each run
  of an issue gets its own branch and worktree. Tests: the rescue, the refused push, a fresh
  branch resetting, two rescues of one branch in one day, a name already taken, and the note
  text against the note rule.

## 0.11.1 — 2026-12-27

A GitHub token in the profile's `.env` no longer quietly replaces a coding run's own token (ENG-228).

- **Why**: Hermes loads the profile's `.env` over the environment a turn starts with, and its
  launch-only exceptions do not include GitHub tokens. A `GH_TOKEN=` line left over from an
  outage made `gh pr create` open every pull request as the person; under Talvan's last-pusher
  approval rule they could never approve their own pull request, and nothing said why for a day.
- **The seat refuses such a run**: when the run has a token, `workspace.guard_run_token` reads the
  one `.env` the turn will load (`HERMES_HOME/.env`; profiles are islands, so no other) and, if it
  sets `GH_TOKEN` or `GITHUB_TOKEN`, ends the run before any git call with the file, the line and
  the fix. The lane goes back. Without a run token the line stays what it was: the machine's own
  credential for the no-token fallback. Event: `workspace.token_shadowed`.
- **`hermes talvan doctor`** warns about the same line, and counts it as a problem on a coding
  seat (`lanes_dir` set), so it is seen before a run is lost.

What to do: update and restart the seat when idle; run `hermes talvan doctor` on each seat machine.

## 0.11.0 — 2026-12-23

Coding runs without a run GitHub token still get a lane and their own branch (the fallback path).

- **Automatic for Tracker-issue runs**: when the run context has no `github` (repo not linked,
  main not protected, app permissions missing) and `lanes_dir` is set, the seat still claims a
  lane, cuts `seat/<handle>/<issue>-<run tail>` from `origin/main`, and reports `workspace`.
- **Local credentials, not an empty askpass**: without a token, `git_env`/`turn_env` leave
  `GIT_ASKPASS` and `GH_TOKEN` alone, so a machine's own `gh` credential helper or `GH_TOKEN`
  can push. `TALVAN_WORKSPACE_NO_GITHUB=1` tells the turn which path it is on.
- **Brief**: new `## Your repository and branch (no run token)` section (work the branch, commit,
  push if credentials work, otherwise say so plainly and name the branch; never merge).
- **Events/log**: `workspace.ready` gains `token: true|false`; `workspace.no_github` records the
  next move (link repo · Protect main · app needs Contents + Administration write) and a
  warning is logged. A failed `git fetch` is tolerated only when no token was handed over.
- `workspace.seat_prefix(handle)` shared with Talvan's slug rules. Tests: 280 pass here (3 new; test_setup needs `hermes pm repair` on this machine).

## 0.10.0 — 2026-12-23

The coding seat: a lane, a branch and the run's GitHub token, so Patch does issue → code → check → PR.

- **Lane pool** (`lanes_dir`): the first free checkout under `lanes_dir` (`lane1`, `lane2` …) is
  claimed with an exclusive lock for a run and released on end. Concurrent runs never share a tree.
- **Branch per run**: a new branch under Talvan's `branch_prefix` (`seat/<handle>/<issue>-<run tail>`)
  from the default branch; a resumed wake (`wake.resume` + `workspace.branch`) checks out that branch
  and keeps its uncommitted work.
- **GitHub token in the turn**: the run's installation token goes to the turn as
  `TALVAN_GITHUB_TOKEN` (and `GH_TOKEN` / `GITHUB_TOKEN`) plus a private askpass script, so
  `git push` and `gh pr create` work without printing the token. The brief gets a
  `## Your repository and branch` section (repo, branch, lane, one-PR rule, never merge).
- **Workspace reported**: every heartbeat and the end carries `workspace` (`host`, `branch`,
  `worktree`, `pr_url` once a step's reply names it), so Talvan keeps it for the next wake.
- **Thread continuation** (`thread_continue`): `hermes chat --continue talvan-<session>
  --create-if-missing`, so a follow-up or send-back keeps its Hermes thread.
- New settings: `lanes_dir`, `workspace_host`, `thread_continue` (env `TALVAN_LANES_DIR`,
  `TALVAN_WORKSPACE_HOST`, `TALVAN_THREAD_CONTINUE`). No behaviour change without them.

What to do: update, set `lanes_dir` + `thread_continue`, restart the seat when idle.

## 0.9.0 — 2026-12-23

An agent can set itself up from Talvan's one-time code, and never handles the token (docs/AGENT-SETUP.md).

- New `hermes talvan connect --code <CODE>` trades the ten-minute, one-use pairing code
  `POST /v1/ai-agent-runtime/pair` and then runs the normal guided setup with the token it
  received: verifies it, writes the profile `.env` (0600), reads the owner from the token, sets
  the mode, starts at login, prints what is running. A wrong, used or expired code names the next
  move and writes nothing.
- The pairing call needs no token, so the client no longer sends an empty `Authorization` header.
- `docs/AGENT-SETUP.md`: a setup manual written for the agent, not the person — the person shares
  the manual link and the one-time code; the agent installs the connector, connects, proves the
  checks and reports back as `@handle`.

What to do: update, then run `hermes talvan connect --code <code>` (or hand the manual to your agent).

## 0.8.2 — 2026-12-21

The seat reports which version is running, and a merged plugin change can no longer sit unshipped (ENG-126).

- Every heartbeat carries `version`, the running plugin version. An older Talvan ignores it.
- A pull request that changes runtime files (`plugin.yaml`, `talvan_linked/**`, root `__init__.py`, `pyproject.toml`, `scripts/**`) fails CI unless `plugin.yaml` moves above the base version. Docs, tests and workflows on their own need no bump.
- On merge to main, a workflow creates the annotated `vX.Y.Z` tag and publishes the GitHub release from the matching CHANGELOG section when `plugin.yaml` is newer than the highest tag. A missing CHANGELOG heading fails the run. A push to main that changes runtime files without moving the version also fails that run, so a merged change cannot sit unshipped behind a green check.

What to do: update, then restart the seat when it is idle.

## 0.8.1 — 2026-12-20

A stopped seat tells Talvan it is stopping, so Talvan marks the machine disconnected at once (ENG-105, ENG-130).

- On a clean stop, after the last run has ended and before the seat releases its lock, the seat
  calls `POST /v1/ai-agent-runtime/stopped`. Talvan then shows the machine disconnected immediately
  and refuses a new ask with the plain `seat_stopped` reason instead of queuing it behind a process
  that is gone. A restarted seat clears the mark with its next request.
- An in-process update restart does not report a stop: the seat never leaves, it re-execs on the
  new code. A failed, cut-off or garbled reply to the stop report is logged and never holds up
  the exit.
- `--once` reports the stop when its one wake is done.

What to do: update, then restart the seat when it is idle.

## 0.8.0 — 2026-12-19

The seat knows Talvan's rules before it writes, and reads the whole ask.

- From 6 to 19 December, 106 of this seat's 887 calls were refused, and 59 of those
  were refused for their form: a note that read as a wall (32), no one-line `why`
  (21), a summary over 2,000 characters (2), bad arguments (4). Each one cost a
  posted step, a refused call on the record and a second model turn.
- The brief now states the numbers up front: 25 words a sentence, 60 a paragraph,
  2,000 characters, no identifiers in the prose, a `why` on every write.
- `notes.py` checks every call the way Talvan will, before posting. It is a port of
  Talvan's `tracker/words.rs`, checked equal to the compiled Rust on the 14 captured
  reports and 4,000 generated strings. A call that would be refused is sent back to
  the model with the counts and its own last answer ("do not redo the work"); the
  step is posted only when it passes. A key in the wrong case (`Why`) is named too. The
  third try posts whatever it has, because
  Talvan decides, not the seat. The events log says `turn.preflight`.
- The task in the brief is the wake's whole ask (ENG-171). It used to be the session
  title: the first line cut to 80 characters.

## 0.7.7 — 2026-12-18

A plugin update waits for the ask in flight, the seat comes back by itself, and a
stopped seat reads stopped (ENG-105).

- An update that lands while a run is working waits. The seat records it, keeps
  driving on the code it loaded, and only when the run has ended does it restart
  onto the new files — itself, in the same process, so nothing has to start it.
  If the restart cannot happen it exits 75, which the boot agent's KeepAlive
  restarts.
- A stop (a signal, `hermes talvan restart`, an update) gives the run in flight up
  to `stop_grace_seconds` (20) to land the step it is on, instead of cancelling it
  the moment the signal arrives. An open long-poll returns at once, and the drain
  and join share one deadline under launchd's 30 s `ExitTimeOut`. A run that still
  cannot finish is given back with a plain reason; it is never closed as if it
  had answered.
- `state` reads `stopped`, never `idle`, whenever the process is down, with
  `stopped_at` and `stop_reason`. The status line says `Stopped at 21:22 on 11 Dec:
  signal 15.` instead of `Last state: idle`. A seat started by hand logs that
  nothing will start it again.
- `hermes talvan status` and `doctor` show `Update waiting` while an update is
  pending. New settings: `stop_grace_seconds`, `update_check_seconds`.

What to do: update. A seat already running keeps its old code until it restarts,
so this release only takes effect from the next start — after it, the next update
applies itself.

## 0.7.6 — 2026-12-17

The degraded state holds, and one stalled slot no longer speaks for the others (ENG-128).

- `Status.set` settles `state` from the facts on every write. The poll loop wrote `idle` when
  a pause ended, which overwrote `degraded` while dead threads were still on the record, so
  the local line and Talvan briefly read quiet again. A person's or the API's verdict
  (`paused`, `refused`, `error`, `stopped`, `no_token`) still wins, and wins over a run in
  flight too: a refusal or stop written while another slot was open used to read `working`
  and then fall to `idle`, losing the verdict.
- `attached` used to be a single field every slot wrote and cleared. A stall in one slot now
  drops only that run's thread and repoints `attached` at the newest thread a live run is on,
  so the other runs stay attached and are never reported as unattached.
- Each `active` entry carries the `thread` it is on, so the status file says which run held a
  thread rather than only which thread was newest.
- Tests: a pause resumes into `degraded` while a dead thread is on record; one slot stalling
  leaves another slot's thread attached, refuses the dead id and reads `degraded` once
  nothing is in flight; a refusal and a stop written beside an open run keep their state
  through `end_run`, and a stop outranks a dead thread.

What to do: update, then restart the seat when it is idle.

## 0.7.5 — 2026-12-16

A turn lost to the model ends the run failed, with the reason (ENG-109).

- A turn that comes back as a provider refusal — a usage or rate limit, a quota, an
  overload, an auth error, a raw API error, or a non-zero exit with no tool call — now
  ends the run failed instead of being posted as a 0-call answer. That holds when the
  turn used a file or shell tool first and then hit the limit.
- A turn that posts no Talvan calls while the brief — a review job or a brief file —
  still expected some now ends the run failed with one plain sentence. A text-only
  final step fails too, even when the referenced file only mentions a tool name. The
  calls it missed are named in the record, not in the sentence the issue reads.
- An ordinary answer that merely starts with an error word — "Status: 500 rows
  imported, 0 failed.", "Model error handling is now covered by tests." — is still an
  answer. So is one that names an error and then says how the work went ("Provider
  error: the fallback retry worked and the run finished."); its text is kept.
- When the failed ending cannot be recorded, the seat retries with the same reason and
  then leaves the run open, rather than closing it as answered.
- `model_error` travels on the failed step and on the ending, so the Talvan runtime
  marks the turn lost and tells the issue.

What to do: update, then restart the seat when it is idle.

## 0.7.4 — 2026-12-16

A thread that stops making progress is stopped, marked dead, and shown (ENG-128).

- A stall used to hand the run to the next model on the same thread, so the seat kept
  driving a thread that was never coming back and read `idle` while it did. A stall now
  ends the run failed with a plain reason ("The thread stopped making progress for 10
  minutes, so the seat stopped it… ask again and it starts on a fresh thread"). A model
  that refuses or is out of usage still hands over to the next model in the order.
- The thread a stalled turn was on is recorded dead in the status file — id, time,
  reason, run and model — and `thread.dead` goes on `events.jsonl`. The seat never
  attaches to a dead id again; the next wake opens a fresh thread.
- `hermes talvan status` reads `degraded: N stalled threads (id, …)` while any thread is
  dead, instead of `idle`, and the dead entries are listed under `--verbose`. The state
  is decided in one place, so the local line and Talvan read the same record.
- The stream's `session_id` is kept on a turn's error, so a turn that goes quiet after it
  started still leaves the id of the thread it was on.

What to do: update, then restart the seat when it is idle.

## 0.7.3 — 2026-12-14

A wake that arrives while the seat is stopping is given back, not started.

- The long-poll can answer with a wake after a stop signal. The supervisor used
  to claim it and start a turn that could never post, because the process that
  posts was leaving. The run then sat open until someone closed it by hand.
- Now the run is ended at once with a plain reason ("The seat was stopping when
  this run arrived, so it was put back for the next start") and the next start
  claims it. The seat log says `put back <run>: the seat is stopping`.

## 0.7.2 — 2026-12-14

A seat runs the model order Talvan sends, instead of one model from a settings
file (ENG-106).

- Every wake carries the agent's model order. The seat now reads it and runs
  down that chain, so a model that refuses or runs out of usage hands the turn
  to the next one instead of ending the run.
- A step reports which model answered, the tokens it used and what it cost.
  When the model switched mid-run, the step names the model that failed and
  why.
- A step no model could run now fails, with a plain reason in words, rather
  than being posted as an empty answer.
- The seat still starts on the model in its own settings when a wake carries no
  order, so an older Talvan keeps working.

What to do: update, then restart the seat when it is idle. A running seat keeps
the code it started with. This release is what lets one provider hitting its
usage limit stop ending runs as answered.

## 0.7.1 — 2026-12-11

0.7.0 broke `hermes talvan`; this fixes it.

- `hermes talvan ...` works again. 0.7.0 declared `--label` twice, and argparse
  refuses that while Hermes wires the command, so every `hermes talvan`
  subcommand fell through to the top-level help — the seat's own
  `hermes talvan run` included. One `--label` now serves both the ask's page
  label and the search's label filter.
- `scripts/release_check.py` now builds the CLI parser, so a bad flag list fails
  the release gate instead of a running seat. `hermes plugins validate` never
  called it.
- `tests/test_cli_parser.py` holds the same line in the suite.

Nothing to change on a seat that is already running: it keeps the code it
started with. Update to get `hermes talvan issue` and `issues` back.

## 0.7.0 — 2026-12-11

A seat can read the record without a job (ENG-64).

- `talvan_get_issue`, `talvan_search_issues` and `talvan_receipt` are tools a
  turn has: one issue and its comments, a Tracker search by phrase and filters,
  and a finished run's receipt. No run, no claim, no step — Talvan answers them
  for the `tvr_` token alone.
- `hermes talvan issue`, `hermes talvan issues` and the existing `receipt` do the
  same from the command line.
- A gate saying no (the look-things-up switch off, the Tracker read level off, a
  read that wants a person, the one-a-second cap) is one plain sentence, and is
  its own error class: it never reads as a revoked token, so nothing stops the
  seat or retries the read.
- Record text comes back inside `<<<RECORDS … RECORDS>>>`, labelled as data, with
  the closing marker escaped so an issue's own text cannot end the fence.

151 tests.

## 0.6.1 — 2026-12-11

A running seat keeps the code it started with. `hermes talvan` and `doctor` now
say so when a newer version is installed: "running 0.5.0, installed 0.6.1 —
restart when idle". No runtime change; 134 tests.

## 0.6.0 — 2026-12-11

Making it usable without reading the README first.

- `hermes talvan` with no command now answers three questions: is it running,
  who can ask it things, and what needs you. `--json` for a script, `-v` for the
  old detail.
- `hermes talvan setup` is the guided first run: the token (hidden), the owner
  id read from the token, how other people are handled, then start at login.
  Safe to run again; `--token-stdin --yes` is the non-interactive path.
- `hermes talvan start`, `stop` and `restart` say what they do. `restart` refuses
  while a run is working; `--force` stops it.
- Doctor warnings end in a `Fix:` line, and `doctor` names the command when the
  token is missing or the seat is stopped.
- `pending` and `drafts` now explain what they hold and what to do next.
- The README starts with three commands and a table of everyday commands.

133 tests.

## 0.5.0 — 2026-12-11

Owner approval is the ask gate.

Talvan holds a message from anyone but the owner (`ask_held`) and starts no
run until the owner approves it there (ENG-35). The seat now checks that flag
itself: `ask_held: true` runs no turn even in draft mode, and `ask_held: false`
is an approved ask that may run. `release_mode: draft` accepts approved
non-owner asks; `refuse` stays a hard local block, even after approval.
`draft_for` is now a legacy fallback only, used when Talvan does not send the
flag — it can no longer widen what the owner approved. A seat with no owner
fails closed even when a server says the ask is approved.

The doctor no longer warns that draft mode is closed with an empty
`draft_for`; approval comes from Talvan. 124 tests.

## 0.4.1 — 2026-12-11

Test-only. 0.4.0's release check was red on one flaky test under load: the
heartbeat-progress test gave a turn 2.2 seconds and a loaded machine could finish
it before a second heartbeat landed. The turn now runs for four seconds, which is
what the test meant to prove. No runtime change; the suite is 118 tests.

## 0.4.0 — 2026-12-11

A seat that is easier to support and harder to misconfigure.

- The seat's issue note is written in three parts, and a note Talvan refuses
  comes back with its counts and asks the turn to try again (ENG-77).
- `hermes talvan doctor --json` prints one JSON object: version, token source and
  hint (never the token), seat and machine, turn argv, supervisor and active runs,
  boot agent, warnings and a problem count. That object is what a bug report
  should carry.
- Doctor now warns about gate configurations that are legal but surprising: a seat
  with `personal_agent` off (any asker's wake runs with your tools), a gate with no
  owner (nothing runs), a name-only gate, `release_mode: draft` with an empty
  `draft_for` (on and closed), and draft mode without the owner gate.
- `events.jsonl` rotates at 2 MB and keeps one backup (`events.jsonl.1`), so a seat
  that runs for months cannot fill a disk with its own bookkeeping. The cap is
  `TALVAN_EVENTS_MAX` for tests and unusual deployments.
- 114 tests (82 under unittest).

## 0.3.1 — 2026-12-11

A bad gateway no longer leaves a healthy seat showing `error`.

- The status used to go to `error` on the first failed long-poll, and `mark_idle`
  refused to clear that state, so one Cloudflare 502 (the edge does this every so
  often while the origin restarts) painted the seat red until a restart. Now a
  transient failure is counted and only shown after three in a row, and any
  successful poll — an empty one or a wake — clears the state and the message at
  once.
- `last_error` holds one readable line (`Error 502: Bad gateway`), not the whole
  Cloudflare JSON body; the body stays in the log.
- `TalvanError.message` prefers a JSON body's `title`/`detail` when it has no
  `error`, so other log lines get the same treatment.
- Tests: 106 (74 under unittest), including a mock 502 followed by a clean poll.

## 0.3.0 — 2026-12-10

Concurrent runs, with the owner and release gates inside each one. This is the
merge of the two seat implementations (ENG-79): the parallel worker design from
Talvan's monorepo and the gates, drafts and receipts from 0.2.0 are now one
supervisor.

- `concurrency` (default 4, 1-32): each slot holds its own long-poll, heartbeat
  and Hermes turn, so a long turn in one slot never delays a claim in another.
  Claims are still serialised in one poll loop, and `flock` still allows one
  supervisor per machine.
- The owner gate, `release_mode` / `drew_on`, grants and drafts run inside the
  run's own thread. A guest ask is gated identically whether one run or four are
  live.
- Re-attach after a restart drives every open run, bounded by slots; shutdown
  cancels every live heartbeat and gives each run back.
- The status file lists `active` runs; `hermes talvan status` shows them.
  Top-level `run`/`task` still name the newest, so older scripts keep working.
- A test-stub turn command no longer gets invoked a second time for the
  session rename.
- 99 tests; no network and no model.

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

