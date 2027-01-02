"""`hermes talvan ...` and `/talvan` — the human side of the seat."""

from __future__ import annotations

import argparse
import getpass
import io
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from . import boot, disk, guide, secrets, supervisor, workspace
from .config import load_settings
from .protocol import Client, Refused, TalvanError

COMMANDS = ("connect", "setup", "status", "doctor", "start", "stop", "restart", "run", "token",
            "install-boot", "uninstall-boot", "boot", "logs", "runs", "receipt", "issue",
            "issues", "pending", "events", "ask", "drafts", "clean")


def setup(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("command", nargs="?", default="status", choices=COMMANDS,
                        help="connect · setup · status (default) · doctor · start · stop · restart · run · token · "
                             "install-boot · uninstall-boot · boot · logs · runs · receipt · issue · "
                             "issues · pending · events · ask · drafts · clean")
    parser.add_argument("--once", action="store_true", help="run: claim at most one wake, then exit")
    parser.add_argument("--wait", type=int, default=None, help="run: long-poll seconds (default 25)")
    parser.add_argument("--verbose", "-v", action="store_true", help="status/run: more detail")
    parser.add_argument("--stdin", action="store_true", help="token: read the token from stdin")
    parser.add_argument("--show", action="store_true", help="token: report where the token is stored")
    parser.add_argument("--lines", "-n", type=int, default=40, help="logs/events: how many lines")
    parser.add_argument("--turn-check", action="store_true", help="doctor: run a tiny Hermes turn to prove the model path")
    parser.add_argument("--json", action="store_true", help="status/doctor: print data, for a script or a bug report")
    parser.add_argument("--clear", action="store_true", help="pending: forget every queued ask")
    parser.add_argument("--prompt", "-p", default="", help="ask: what the seat should do")
    parser.add_argument("--product", default="", help="ask: tracker, chat, crm or support")
    parser.add_argument("--label", default="",
                        help="ask: how the ask reads on the session page · issues: a label's name or id")
    parser.add_argument("--id", default="", help="drafts: print one draft by the id `drafts` shows")
    parser.add_argument("--run", default="", help="receipt: the run (agr_…) or session (ags_…) to read")
    parser.add_argument("--issue", default="", help="issue: an identifier (ENG-64), an id or a link")
    parser.add_argument("--q", default="", help="issues: words in the title or description")
    parser.add_argument("--mine", action="store_true", help="issues: only the issues this agent filed or was handed")
    parser.add_argument("--team", default="", help="issues: a team's key (ENG), name or id")
    parser.add_argument("--project", default="", help="issues: a project's name or id")
    parser.add_argument("--status", default="", help="issues: a status name or kind (open, started, done)")
    parser.add_argument("--assignee", default="", help="issues: me, none, @name, an email or an id")
    parser.add_argument("--delegate", default="", help="issues: the agent an issue is handed to")
    parser.add_argument("--updated-since", dest="updated_since", default="", help="issues: 7d, 24h, a date or a time")
    parser.add_argument("--comments", type=int, default=0, help="issue: how many comments to read")
    parser.add_argument("--space", default="", help="issue/issues: which Tracker, by name or id")
    parser.add_argument("--limit", type=int, default=0, help="issues: how many to show (up to 50)")
    parser.add_argument("--cursor", default="", help="issues/issue: next_cursor from the page before")
    parser.add_argument("--token-stdin", action="store_true",
                        help="setup: read the tvr_ token from stdin instead of asking")
    parser.add_argument("--code", default="",
                        help="connect: the one-time code Talvan shows for this agent (ten minutes, one use)")
    parser.add_argument("--owner-id", default="", help="setup: the Talvan user id that owns this seat")
    parser.add_argument("--mode", choices=("draft", "refuse"), default="",
                        help="setup: how other people's messages are handled")
    parser.add_argument("--api-base", default="", help="setup: a Talvan API other than https://api.talvan.app")
    parser.add_argument("--no-boot", action="store_true", help="setup: do not start it at login")
    parser.add_argument("--yes", "-y", action="store_true",
                        help="setup: take the defaults instead of asking (needs --token-stdin or a stored token)")
    parser.add_argument("--force", action="store_true", help="restart: stop a run that is still working")
    parser.add_argument("--dry-run", action="store_true",
                        help="clean: say what would be freed, remove nothing")


def handle(args: argparse.Namespace) -> int:
    command = getattr(args, "command", "status") or "status"
    try:
        if command == "connect":
            return _connect(args)
        if command == "setup":
            return _setup(args)
        if command == "status":
            return _status(as_json=bool(getattr(args, "json", False)),
                           verbose=bool(getattr(args, "verbose", False)))
        if command == "start":
            return _start()
        if command == "stop":
            return _stop()
        if command == "restart":
            return _restart(force=bool(getattr(args, "force", False)))
        if command == "doctor":
            return _doctor(turn_check=bool(getattr(args, "turn_check", False)),
                           as_json=bool(getattr(args, "json", False)))
        if command == "run":
            settings = load_settings()
            if getattr(args, "wait", None):
                settings.wait_seconds = max(1, min(25, int(args.wait)))
            return supervisor.Seat(settings).run_forever(once=bool(getattr(args, "once", False)))
        if command == "token":
            return _token(stdin=bool(getattr(args, "stdin", False)), show=bool(getattr(args, "show", False)))
        if command == "install-boot":
            state = boot.install(quiet=False)
            print(f"installed {state['plist']}")
            print(f"launchd: {state['state']} (pid {state['pid']}), loaded={state['loaded']}")
            seat = _seat_after_boot(int(state["pid"]), timeout=20)
            if seat.get("matches"):
                print(f"seat:    {seat.get('state')} (pid {seat.get('pid')}), "
                      f"token from {seat.get('token_source')}")
            elif seat.get("waiting"):
                print(f"seat:    waiting for another supervisor (pid {seat.get('pid')}) to release "
                      "the long-poll; this job takes over within 15 s of it exiting")
            else:
                raise RuntimeError(
                    "launchd runs the job, but the seat did not come up under it.\n"
                    f"  launchd pid: {state['pid']}\n"
                    f"  seat status: {seat}\n" + boot._stderr_tail()
                )
            print(f"verify:  launchctl print {boot.service_name()}")
            return 0
        if command == "uninstall-boot":
            existed = boot.uninstall()
            print("boot agent removed." if existed else "no boot agent was installed.")
            return 0
        if command == "boot":
            state = boot.status()
            print(json.dumps(state, indent=2))
            return 0
        if command == "logs":
            print(boot.tail(int(getattr(args, "lines", 40))))
            return 0
        if command == "runs":
            return _runs()
        if command == "receipt":
            return _receipt(str(getattr(args, "run", "") or ""))
        if command == "issue":
            return _issue(args)
        if command == "issues":
            return _issues(args)
        if command == "pending":
            return _pending(clear=bool(getattr(args, "clear", False)))
        if command == "drafts":
            return _drafts(str(getattr(args, "id", "") or ""))
        if command == "events":
            return _events(int(getattr(args, "lines", 40) or 40))
        if command == "ask":
            return _ask(str(getattr(args, "prompt", "") or ""),
                        product=str(getattr(args, "product", "") or ""),
                        label=str(getattr(args, "label", "") or ""))
        if command == "clean":
            return _clean(dry_run=bool(getattr(args, "dry_run", False)))
    except secrets.TokenError as exc:
        print(str(exc), file=sys.stderr)
        return 4
    except Refused as exc:
        print(f"Talvan refused this token ({exc.status}): {exc.message}", file=sys.stderr)
        return 3
    except TalvanError as exc:
        print(f"Talvan: {exc.message}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 5
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # `hermes talvan status | head` closes the pipe early; that is not an error.
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 0
    return 1


# --------------------------------------------------------------------- status

def _status(as_json: bool = False, verbose: bool = False) -> int:
    data = supervisor.effective_status()
    settings = load_settings()
    pending = len(supervisor.list_pending())
    drafts = len(list((supervisor.data_dir() / "drafts").glob("*.md")))
    alive = bool(data) and supervisor.pid_alive(data.get("pid"))
    if as_json:
        print(json.dumps({
            "version": supervisor.VERSION,
            "running": alive,
            "status": data or {},
            "settings": {"personal_agent": settings.personal_agent,
                         "owner_id": settings.owner_id, "owner_names": settings.owner_names,
                         "release_mode": settings.release_mode, "api_base": settings.api_base},
            "pending": pending, "drafts": drafts,
        }, indent=2, ensure_ascii=False))
        return 0
    if not data:
        try:
            secrets.read_token(supervisor.data_dir())
            print(f"Talvan Connect {supervisor.VERSION}\n\n"
                  "Ready — the token is stored, but the seat has not run yet.\n\n"
                  "Start it: hermes talvan start")
        except secrets.TokenError:
            print("\n".join(guide.status_lines(version=supervisor.VERSION, status={},
                                               alive=False, settings=settings)))
        return 0
    print("\n".join(guide.status_lines(
        version=supervisor.VERSION, status=data, alive=alive, settings=settings,
        pending=pending, drafts=drafts, verbose=verbose)))
    return 0


def _ask_line(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        answer = ""
    return answer or default


def _set_setting(key: str, value: str) -> None:
    """Save one plugin setting through the Hermes CLI, so config.yaml stays the one source."""
    import shutil

    exe = shutil.which("hermes") or "hermes"
    path = f"plugins.entries.talvan-linked-seat.settings.{key}"
    try:
        done = subprocess.run([exe, "config", "set", path, str(value)],
                              capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise RuntimeError("the `hermes` command is not on PATH; set the value by hand:\n"
                           f"  hermes config set {path} {value}") from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()[-1:] or ["unknown error"]
        raise RuntimeError(f"could not save {key}: {detail[0]}\n"
                           f"  set it by hand: hermes config set {path} {value}")


def _connect(args: argparse.Namespace) -> int:
    """Trade the one-time code Talvan shows for the runtime token, then set the seat up.

    One command an agent can run from a manual: no token is copied, no file is touched until
    Talvan accepts the code, and the rest is the same guided setup as `hermes talvan setup`.
    """
    code = str(getattr(args, "code", "") or "").strip()
    if not code and not sys.stdin.isatty():
        code = sys.stdin.readline().strip()
    if not code and sys.stdin.isatty():
        code = getpass.getpass("   Paste the code Talvan shows (input hidden): ").strip()
    if not code:
        print("A code from Talvan is needed: Agents → the agent → Where it runs → "
              "Run it on your machine.", file=sys.stderr)
        return 2
    settings = load_settings()
    api_base = (getattr(args, "api_base", "") or "").strip() or settings.api_base
    try:
        got = Client(api_base, "").pair(code)
    except TalvanError as exc:
        print(f"Talvan said: {exc.message}", file=sys.stderr)
        print("Ask for a new code in Talvan: Agents → the agent → Where it runs → "
              "Run it on your machine.", file=sys.stderr)
        return 2
    token = str(got.get("token") or "").strip()
    agent = got.get("agent") or {}
    if not token:
        print("Talvan did not answer with a token for that code.", file=sys.stderr)
        return 2
    print(f"   ✓ Code accepted — {agent.get('name') or 'the agent'} "
          f"(@{agent.get('handle') or '?'})\n")
    saved_stdin = sys.stdin
    sys.stdin = io.StringIO(token + "\n")
    try:
        args.token_stdin = True
        args.yes = True
        return _setup(args)
    finally:
        sys.stdin = saved_stdin


def _setup(args) -> int:
    """A guided first run: token, owner, how other people are handled, and start it."""
    interactive = sys.stdin.isatty() and not bool(getattr(args, "yes", False))
    print(f"Talvan Connect {supervisor.VERSION} — setup\n")
    if not interactive and not getattr(args, "token_stdin", False):
        try:
            secrets.read_token(supervisor.data_dir())
        except secrets.TokenError:
            print("A token is needed first. For a script or an agent:\n"
                  "  echo tvr_… | hermes talvan setup --token-stdin --yes\n"
                  "Or run `hermes talvan setup` in a terminal to be asked.", file=sys.stderr)
            return 2

    try:
        token, _source = secrets.read_token(supervisor.data_dir())
    except secrets.TokenError:
        token = ""
    new_token = False
    if getattr(args, "token_stdin", False):
        token = sys.stdin.readline().strip()
        new_token = bool(token)
        if not token:
            print("No token came on stdin.", file=sys.stderr)
            return 2
    elif not token:
        if not interactive:
            print("No token is stored and none came on stdin. Use --token-stdin.", file=sys.stderr)
            return 2
        print("1. The runtime token\n"
              "   In Talvan: Settings → Agents → this agent → Runtime token. It starts with tvr_.")
        token = getpass.getpass("   Paste it (input hidden): ").strip()
        new_token = bool(token)
        if not token:
            print("No token entered.", file=sys.stderr)
            return 2

    settings = load_settings()
    api_base = (getattr(args, "api_base", "") or "").strip() or settings.api_base
    client = Client(api_base, token)
    try:
        me = client.me()
    except Refused as exc:
        print(f"That token was refused ({exc.status}): {exc.message}", file=sys.stderr)
        print("Copy the current runtime token again from Talvan, or check --api-base.", file=sys.stderr)
        return 3
    except TalvanError as exc:
        print(f"Could not reach Talvan at {api_base}: {exc.message}", file=sys.stderr)
        return 2
    agent = me.get("agent") or {}
    if new_token:
        secrets.write_env_token(token)
    print(f"   ✓ {agent.get('name') or 'the agent'} (@{agent.get('handle') or '?'}) — the token works.\n")

    owner_id = ((getattr(args, "owner_id", "") or "").strip()
                or str(agent.get("owner_id") or "").strip()
                or str(settings.owner_id or "").strip())
    if not owner_id and interactive:
        print("2. Who owns this seat?")
        if agent.get("owner_id"):
            print(f"   Talvan says {agent.get('owner_id')}.")
        else:
            print("   This agent belongs to the organisation, not to one person.")
        owner_id = _ask_line("   Your Talvan user id (usr_…), or Enter for an open team seat")
    personal = bool(owner_id)
    print(f"   {'Only you can ask it things.' if personal else 'Anyone in Talvan can ask it things.'}\n")

    mode = (getattr(args, "mode", "") or "").strip()
    if not mode:
        current = "1" if settings.release_mode == "draft" else "2"
        if interactive:
            print("3. When someone else messages it")
            print("   1) Ask me first — their message waits for your approval in Talvan,")
            print("      and the reply is held for you unless it stays inside their access.")
            print("   2) Refuse — only you can use it.")
            choice = _ask_line("   Choose 1 or 2", current)
            mode = "draft" if choice.strip().startswith("1") else "refuse"
        else:
            mode = settings.release_mode or ("draft" if personal else "refuse")
    if not personal and mode == "draft":
        print("   Draft mode needs an owner to approve asks, so it stays refuse for now.")
        mode = "refuse"
    print(f"   Other people: {'approve each ask first; replies held for you' if mode == 'draft' else 'refused'}\n")

    wanted = {
        "personal_agent": "true" if personal else "false",
        "release_mode": mode,
        "owner_id": owner_id,
    }
    if (getattr(args, "api_base", "") or "").strip():
        wanted["api_base"] = api_base
    for key, value in wanted.items():
        _set_setting(key, value)
    settings = load_settings()

    running = supervisor.pid_alive((supervisor.read_status() or {}).get("pid"))
    started = running
    if sys.platform == "darwin":
        if not running and not bool(getattr(args, "no_boot", False)):
            if not interactive or _ask_line("Start it now and at login? (Y/n)", "Y").lower().startswith("y"):
                out = boot.install(quiet=False)
                started = True
                print(f"   Started (pid {out.get('pid')}); it will start again at login.")
        elif running:
            if not boot.status().get("installed"):
                print("   The running seat keeps its old settings until you stop and start it again.")
            elif (supervisor.read_status() or {}).get("state") in ("working", "waiting for the gateway"):
                print("   It is working now; the new settings apply at its next start.")
            else:
                _restart(force=False)
                started = True
        else:
            print("   Start it later with: hermes talvan start")
    else:
        print("   This build runs in the foreground here: hermes talvan run")

    print("\nDone.")
    print(f"  Owner          {owner_id or 'none (open team seat)'}")
    print(f"  Other people   {guide.other_people(settings)}")
    print(f"  Running        {'yes' if started else 'not yet — hermes talvan start'}")
    print('  Try            message it in Talvan, or hermes talvan ask -p "summarise my open issues"')
    return 0


def _start() -> int:
    if sys.platform != "darwin":
        print("No background service on this system.\n"
              "  Start it in a terminal with: hermes talvan run")
        return 1
    state = boot.status()
    if state.get("loaded") and supervisor.pid_alive(state.get("pid")):
        print(f"Already running (pid {state.get('pid')}).")
        return 0
    out = boot.install(quiet=False)
    seat = _seat_after_boot(int(out["pid"]), timeout=20)
    if not seat.get("matches"):
        raise RuntimeError("launchd started the job, but the seat did not come up.\n"
                           f"  launchd pid: {out['pid']}\n" + boot._stderr_tail())
    print(f"Started (pid {seat.get('pid')}). It will start again at login.")
    return 0


def _stop() -> int:
    if sys.platform != "darwin":
        print("Stop the foreground process with Ctrl-C in its terminal.")
        return 1
    existed = boot.uninstall()
    print("Stopped. It will not start at login." if existed
          else "It was not running as a background service.")
    return 0


def _restart(force: bool = False) -> int:
    if sys.platform != "darwin":
        print("Restart the foreground process yourself: Ctrl-C, then hermes talvan run.")
        return 1
    state = boot.status()
    if not state.get("installed"):
        print("No background service is installed. Start one with: hermes talvan start")
        return 1
    current = supervisor.read_status() or {}
    if current.get("state") in ("working", "waiting for the gateway") and not force:
        print("It is working on a run. Wait for it to finish, then run this again,\n"
              "or add --force to stop the run now.")
        return 1
    if not state.get("loaded"):
        out = boot.install(quiet=False)
        print(f"Started (pid {out.get('pid')}).")
        return 0
    done = subprocess.run(["launchctl", "kickstart", "-k", boot.service_name()],
                          capture_output=True, text=True)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip() or "unknown error"
        raise RuntimeError(f"launchctl could not restart the seat: {detail}")
    print("Restarted. New settings apply.")
    return 0


def _runs() -> int:
    settings = load_settings()
    client = Client(settings.api_base, secrets.read_token(supervisor.data_dir())[0])
    runs = client.open_runs()
    print(json.dumps(runs, indent=2, ensure_ascii=False))
    return 0


def _receipt(run: str) -> int:
    """What a run did, after it ended: read from the stored rows, not its lease (ENG-45).

    This is how a seat proves what it did once the run has given its lease back — the context
    route needs a live lease and answers 409 once the run has ended.
    """
    run = (run or "").strip()
    if not run:
        print("Which run?  hermes talvan receipt --run agr_…   (or ags_… for a session's latest run)",
              file=sys.stderr)
        return 2
    settings = load_settings()
    client = Client(settings.api_base, secrets.read_token(supervisor.data_dir())[0])
    print(_receipt_text(client.receipt(run)))
    return 0


def _receipt_text(r: dict) -> str:
    """A receipt as a person reads it: outcome first, then what it touched. Pure."""
    if not r:
        return "Nothing came back for that run."
    lines = []
    head = f"run {r.get('run') or '?'} · {r.get('run_state') or '?'}"
    if r.get("ended_at"):
        head += f" · ended {r['ended_at']}"
    lines.append(head)
    # The one sentence the seat wrote about what it did; prose, so it goes first.
    if r.get("outcome"):
        lines.append(f"  outcome    {r['outcome']}")
    if r.get("end_reason"):
        lines.append(f"  reason     {r['end_reason']}")
    calls = [c for c in (r.get("calls") or []) if isinstance(c, dict)]
    if calls:
        ok = sum(1 for c in calls if c.get("ok") is not False)
        bad = [c.get("name") for c in calls if c.get("ok") is False]
        names = ", ".join(str(c.get("name")) for c in calls if c.get("name"))
        lines.append(f"  calls      {ok}/{len(calls)} ok" + (f"; refused: {', '.join(map(str, bad))}" if bad else ""))
        if names:
            lines.append(f"  tools      {names}")
    files = [f for f in (r.get("files_changed") or []) if isinstance(f, str)]
    lines.append(f"  files      {len(files)}" + (f": {', '.join(files)}" if files else ""))
    if r.get("started_at"):
        lines.append(f"  started    {r['started_at']}")
    return "\n".join(lines)


def _issue(args: argparse.Namespace) -> int:
    """One issue with its comments, read as the seat between jobs (ENG-64)."""
    issue = str(getattr(args, "issue", "") or "").strip()
    if not issue:
        print("Which issue?  hermes talvan issue --issue ENG-64", file=sys.stderr)
        return 2
    settings = load_settings()
    client = Client(settings.api_base, secrets.read_token(supervisor.data_dir())[0])
    got = client.issue(issue, comments=int(getattr(args, "comments", 0) or 0) or None,
                       cursor=str(getattr(args, "cursor", "") or "") or None,
                       space=str(getattr(args, "space", "") or "") or None)
    if bool(getattr(args, "json", False)):
        print(json.dumps(got, indent=2, ensure_ascii=False))
        return 0
    print(_issue_text(got))
    return 0


def _issues(args: argparse.Namespace) -> int:
    """Tracker search, read as the seat between jobs (ENG-64)."""
    q = {k: getattr(args, k, "") for k in ("q", "team", "project", "status", "assignee",
                                           "delegate", "updated_since", "label", "space", "cursor")}
    q = {k: v for k, v in q.items() if v}
    if bool(getattr(args, "mine", False)):
        q["mine"] = True
    if int(getattr(args, "limit", 0) or 0):
        q["limit"] = int(args.limit)
    settings = load_settings()
    client = Client(settings.api_base, secrets.read_token(supervisor.data_dir())[0])
    got = client.issues(q)
    if bool(getattr(args, "json", False)):
        print(json.dumps(got, indent=2, ensure_ascii=False))
        return 0
    print(_issues_text(got))
    return 0


def _issue_text(got: dict) -> str:
    """An issue as a person reads it: what it is, then its comments oldest first. Pure."""
    issue = (got or {}).get("issue") or {}
    if not issue:
        return "Nothing came back for that issue."
    status = issue.get("status") or {}
    lines = [f"{(issue.get('identifier') or '?')}  {issue.get('title') or ''}".rstrip()]
    bits = [f"status {status.get('name') if isinstance(status, dict) else status or '?'}"]
    team = issue.get("team") or {}
    if team.get("key"):
        bits.append(f"team {team['key']}")
    if issue.get("priority"):
        bits.append(f"priority {issue['priority']}")
    if issue.get("url"):
        bits.append(str(issue["url"]))
    lines.append("  " + " · ".join(str(b) for b in bits))
    comments = [c for c in (got.get("comments") or []) if isinstance(c, dict)]
    lines.append(f"  {len(comments)} comment{'s' if len(comments) != 1 else ''}")
    for c in comments:
        who = ((c.get("author") or {}).get("name") or c.get("author_name")
               or (c.get("author") or {}).get("id") or "someone")
        said = c.get("said") or {}
        text = said.get("text") if isinstance(said, dict) else said
        if not text:
            text = c.get("body") or ""
        first = " ".join(str(text).split())
        lines.append(f"    {who}: {first[:160]}{'…' if len(first) > 160 else ''}")
    if got.get("next_cursor"):
        lines.append(f"  more comments: --cursor {got['next_cursor']}")
    return "\n".join(lines)


def _issues_text(got: dict) -> str:
    """A search as a person reads it: one line an issue. Pure."""
    issues = [i for i in ((got or {}).get("issues") or []) if isinstance(i, dict)]
    if not issues:
        return "No issues matched."
    lines = []
    for i in issues:
        status = i.get("status") or {}
        name = status.get("name") if isinstance(status, dict) else status
        lines.append(f"{(i.get('identifier') or '?'):<9} {str(name or '?'):<12} {i.get('title') or ''}"
                     .replace("  ", " ").rstrip())
    if got.get("next_cursor"):
        lines.append(f"    {len(issues)} shown; more: --cursor {got['next_cursor']}")
    return "\n".join(lines)


def _ask(prompt: str, product: str = "", label: str = "") -> int:
    """Start a run from this machine: Talvan opens the session as the seat's owner."""
    text = (prompt or "").strip()
    if not text:
        print('What should the seat do?  hermes talvan ask --prompt "file the nine issues"',
              file=sys.stderr)
        return 2
    settings = load_settings()
    client = Client(settings.api_base, secrets.read_token(supervisor.data_dir())[0])
    try:
        out = client.start_session(text, product=product or None, label=label or None)
    except TalvanError as exc:
        hint = " (this Talvan has no self-start route yet)" if exc.status == 404 else ""
        print(f"could not start a session: {exc.message}{hint}", file=sys.stderr)
        return 1
    session = out.get("session") or {}
    print(f"started {session.get('id') or 'a session'}"
          f"{' — ' + str(session.get('title')) if session.get('title') else ''}")
    print("the seat claims it on its next long-poll; `hermes talvan status` shows it working")
    if out.get("estimate"):
        print(f"estimate {json.dumps(out['estimate'], ensure_ascii=False)}")
    return 0


def _pending(clear: bool = False) -> int:
    """Asks from other people the seat refused, waiting for the owner."""
    if clear:
        print(f"forgot {supervisor.clear_pending()} queued ask(s)")
        return 0
    rows = supervisor.list_pending()
    if not rows:
        print("No asks are waiting.")
        return 0
    print(f"{len(rows)} ask{'' if len(rows) == 1 else 's'} from other people did not run:\n")
    for row in rows:
        print(f"- {row.get('at') or '?'}  {row.get('asker_name') or row.get('asker_id') or 'someone'}: "
              f"{str(row.get('task') or '').strip()[:200]}")
        print(f"    reason: {row.get('reason') or 'not the owner'}")
    print("\nTo let a person's asks run: approve them in Talvan, and set `release_mode: draft`")
    print("(`hermes talvan setup`). The server holds their next message for you first.")
    print("`hermes talvan pending --clear` forgets this local list.")
    return 0


def _drafts(one: str = "") -> int:
    """Replies the seat wrote to someone other than the owner and did not release (ENG-51).

    Each draft is a file with its asker, its labels and the reason it was held. `--id` prints one
    in full so the owner can read it, send it, or turn the hold into a standing grant.
    """
    folder = supervisor.data_dir() / "drafts"
    files = sorted(folder.glob("*.md")) if folder.is_dir() else []
    if not files:
        print("No replies are waiting.\n"
              "The seat saves one here when it answers someone else and cannot show that every\n"
              "page it used is inside their access.")
        return 0
    if one:
        hit = next((f for f in files if one in f.name), None)
        if not hit:
            print(f"No draft matches {one!r}. `hermes talvan drafts` lists them.", file=sys.stderr)
            return 1
        print(hit.read_text(encoding="utf-8"))
        return 0
    shown = 0
    for path in files[-20:]:
        head = {}
        text = path.read_text(encoding="utf-8")
        if text.startswith("<!-- draft"):
            try:
                head = json.loads(text.split("-->", 1)[0].split("draft", 1)[1].strip())
            except ValueError:
                head = {}
        asker = head.get("asker") or {}
        print(f"- {path.stem}  {asker.get('name') or asker.get('id') or 'someone'}: "
              f"{str(head.get('session_title') or '')[:80]}")
        print(f"    held because {head.get('reason') or '?'}"
              f"{' · drew on ' + ', '.join(head.get('drew_on') or []) if head.get('drew_on') else ''}")
        shown += 1
    if len(files) > shown:
        print(f"\n{len(files) - shown} older draft(s) in {folder}.")
    print("\nRead one: hermes talvan drafts --id <stem>")
    print("Then reply to the person in Talvan, or give the seat a standing grant (README: grants).")
    return 0


def _events(lines: int = 40) -> int:
    """The seat's own durable record: what it claimed, asked, and what Talvan answered."""
    rows = supervisor.read_events(limit=lines)
    if not rows:
        print("No events recorded yet.")
        return 0
    for row in rows:
        kind = row.get("kind")
        rest = {k: v for k, v in row.items() if k not in ("at", "kind")}
        print(f"{row.get('at')}  {kind}  {json.dumps(rest, ensure_ascii=False)[:400]}")
    return 0


# --------------------------------------------------------------------- doctor

def gate_warnings(settings) -> list[str]:
    """Configuration that is legal but will surprise the person running it."""
    warnings: list[str] = []
    if not settings.personal_agent:
        warnings.append(
            "personal_agent is off: any asker's wake runs a turn with this profile's tools, "
            "files and memory. Fix: `hermes talvan setup` turns it on for a personal seat.")
    elif not settings.owner_id and not settings.owner_names:
        warnings.append(
            "personal_agent is on but no owner is configured: the gate fails closed, so every "
            "non-owner wake is refused and nothing runs. Fix: `hermes talvan setup` reads your "
            "user id from the token.")
    elif not settings.owner_id:
        warnings.append(
            "owner_id is empty: the gate is matching display names, which anyone can set. "
            "Fix: `hermes talvan setup --owner-id usr_…` (or copy it from `hermes talvan events -n 5`).")
    if not settings.personal_agent and settings.release_mode == "draft":
        warnings.append(
            "release_mode is draft but personal_agent is off: the owner gate is not running, so "
            "draft mode never applies. Fix: turn the owner rule on in `hermes talvan setup`.")
    return warnings


def token_shadow_warning(env_file: Path, coding: bool = True) -> Optional[str]:
    """A GitHub token in the profile's ``.env``, which would replace a coding run's own (ENG-228).

    Hermes loads that file over the turn's environment, so the run's pull requests would be
    opened as the person, who could then never approve them. On a coding seat (a ``lanes_dir``
    set) the seat refuses such a run; this says so before one is lost. Without coding lanes the
    line shadows nothing, so only the fact is stated.
    """
    shadow = workspace.shadowed_github_token(env_file)
    if shadow is None:
        return None
    name, number = shadow
    if not coding:
        return (f"{env_file}:{number} sets {name}: a coding run's pull requests would be opened "
                f"as you, and you could never approve them. Fix: delete or comment out the "
                f"{name} line if this seat runs coding lanes.")
    return (f"{env_file}:{number} sets {name}: Hermes loads the profile's .env over the turn's "
            "environment, so a coding run's pull requests would be opened as you, and you could "
            f"never approve them. The seat refuses such a run. Fix: delete or comment out the "
            f"{name} line.")


def diagnose(turn_check: bool = False) -> dict:
    """Everything `hermes talvan doctor` knows, as data a bug report can carry."""
    settings = load_settings()
    report: dict = {
        "version": supervisor.VERSION,
        "api_base": settings.api_base,
        "settings_source": settings.source,
        "token": {"present": False, "source": None, "hint": None},
        "seat": None,
        "machine": None,
        "turn": {"argv": supervisor_argv(settings)[1:], "checked": False},
        "supervisor": {},
        "boot": {},
        "warnings": gate_warnings(settings),
        "problems": 0,
    }

    token = ""
    try:
        token, source = secrets.read_token(supervisor.data_dir())
        report["token"] = {"present": True, "source": source, "hint": secrets.redact(token)}
    except secrets.TokenError as exc:
        report["token"] = {"present": False, "error": str(exc)}
        report["problems"] += 1

    if token:
        try:
            me = Client(settings.api_base, token).me()
            agent = me.get("agent") or {}
            runtime = me.get("runtime") or {}
            report["seat"] = {k: agent.get(k) for k in ("name", "handle", "state", "runtime")}
            report["machine"] = {k: runtime.get(k) for k in ("name", "linked_at", "last_seen_at")}
            if agent.get("runtime") != "linked":
                report["problems"] += 1
                report["seat"]["warning"] = (
                    "this seat is not linked; Talvan will not deliver work to it")
            if agent.get("state") != "active":
                report["problems"] += 1
                report["seat"]["warning"] = "the agent is paused or off"
        except Refused as exc:
            report["seat"] = {"error": f"REFUSED ({exc.status}): {exc.message}"}
            report["problems"] += 1
        except TalvanError as exc:
            report["seat"] = {"error": f"unreachable: {exc.message}"}
            report["problems"] += 1

    shadow = token_shadow_warning(workspace.profile_env_file(), coding=bool(settings.lanes_dir))
    if shadow:
        report["warnings"].append(shadow)
        if settings.lanes_dir:
            # A coding seat would refuse every run that has a token until the line is gone.
            report["problems"] += 1

    if turn_check:
        from .hermes_turn import TurnError, run_turn
        report["turn"]["checked"] = True
        try:
            out = run_turn("Reply with the single word: pong", settings, timeout=180)
            report["turn"].update(ok=True, text=out.text[:60], duration_ms=out.duration_ms)
        except TurnError as exc:
            report["turn"].update(ok=False, error=str(exc),
                                  stderr="\n".join((exc.stderr or "").splitlines()[-8:]))
            report["problems"] += 1

    status = supervisor.effective_status()
    alive = supervisor.pid_alive(status.get("pid"))
    report["supervisor"] = {"running": bool(alive), "pid": status.get("pid"),
                            "state": status.get("state", "never started"),
                            "stopped_at": status.get("stopped_at"),
                            "stop_reason": status.get("stop_reason"),
                            "update_pending": status.get("update_pending"),
                            "version": status.get("version"),
                            "concurrency": status.get("concurrency"),
                            "active": status.get("active") or []}
    if alive and status.get("version") and status["version"] != supervisor.VERSION:
        report["warnings"].append(
            f"the running seat is {status['version']} but {supervisor.VERSION} is installed; "
            "it keeps the code it started with. Restart when idle: hermes talvan restart")
    b = boot.status()
    report["boot"] = {"state": b["state"], "loaded": b["loaded"], "pid": b["pid"],
                      "installed": b["installed"], "label": b.get("label"),
                      "plist": b.get("plist")}
    if not b["loaded"]:
        report["problems"] += 1
    return report


def _doctor(turn_check: bool = False, as_json: bool = False) -> int:
    report = diagnose(turn_check)
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["problems"] == 0 else 1

    print(f"Version         {report['version']}")
    print(f"API base        {report['api_base']}   (settings: {report['settings_source']})")

    token = report["token"]
    if token.get("present"):
        print(f"Token           {token['hint']} from {token['source']}")
    else:
        print(f"Token           MISSING — {token.get('error')}")
        print("                Fix: hermes talvan setup")

    seat = report.get("seat") or {}
    if seat.get("name"):
        print(f"Seat            {seat.get('name')} (@{seat.get('handle')}), state "
              f"{seat.get('state')}, runtime {seat.get('runtime')}")
        machine = report.get("machine") or {}
        print(f"Machine         {machine.get('name')} (linked {machine.get('linked_at')}, "
              f"last seen {machine.get('last_seen_at')})")
    elif seat.get("error"):
        print(f"Seat            {seat['error']}")
    if seat.get("warning"):
        print(f"                WARNING: {seat['warning']}")

    print(f"Turn            {' '.join(report['turn']['argv'])}")
    if report["turn"].get("checked"):
        if report["turn"].get("ok"):
            print(f"                model answered: {report['turn']['text']!r} "
                  f"({report['turn'].get('duration_ms')} ms)")
        else:
            print(f"                MODEL FAILED: {report['turn'].get('error')}")
            if report["turn"].get("stderr"):
                print("\n".join("                " + line
                                for line in report["turn"]["stderr"].splitlines()))

    sup = report["supervisor"]
    print(f"Supervisor      {'running, pid ' + str(sup.get('pid')) if sup.get('running') else 'not running'}"
          f" (state {sup.get('state')})")
    if not sup.get("running"):
        stopped = guide.when(sup.get("stopped_at"))
        reason = sup.get("stop_reason")
        if stopped and reason:
            print(f"                Stopped {stopped}: {reason}")
        elif stopped:
            print(f"                Stopped {stopped}")
        print("                Fix: hermes talvan start")
    elif sup.get("update_pending"):
        print("                An update is on disk; it is applied when the run in flight ends")
    b = report["boot"]
    print(f"Boot agent      {b['state']}, loaded={b['loaded']}, pid={b['pid']}"
          + ("" if b["installed"] else "  (plist not installed)"))
    if b.get("label"):
        print(f"                job {b['label']} ({b.get('plist') or 'no plist'})")
    if not b["loaded"]:
        print("                Fix: hermes talvan start")
    for warning in report["warnings"]:
        print(f"Warning         {warning}")
    print()
    if report["problems"] == 0:
        print("OK")
    else:
        print(f"{report['problems']} problem(s) above. For a bug report: hermes talvan doctor --json")
    return 0 if report["problems"] == 0 else 1


def supervisor_argv(settings):
    from .hermes_turn import hermes_argv

    return hermes_argv(settings)


def _seat_after_boot(launchd_pid: int, timeout: float = 20.0) -> dict:
    """Wait until the seat's own status is written by this launchd process.

    ``matches`` is the proof install-boot needs: the process launchd started is the
    one holding the long-poll, and it named where it read the token.
    """
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        last = supervisor.read_status() or {}
        pid = last.get("pid")
        if pid == launchd_pid and supervisor.pid_alive(pid):
            last["matches"] = True
            return last
        if pid and pid != launchd_pid and supervisor.pid_alive(pid) and last.get("state") in (
                "waiting", "idle", "working", "waiting for the gateway"):
            last["waiting"] = True
            return last
        time.sleep(1.0)
    last["matches"] = False
    return last


# --------------------------------------------------------------------- token

def _token(stdin: bool = False, show: bool = False) -> int:
    if show:
        try:
            token, source = secrets.read_token(supervisor.data_dir())
        except secrets.TokenError as exc:
            print(str(exc), file=sys.stderr)
            return 4
        print(f"{secrets.redact(token)} from {source}")
        return 0
    if stdin:
        token = sys.stdin.readline()
    else:
        token = getpass.getpass("Paste the Talvan runtime token (tvr_…), input hidden: ")
    secrets.write_env_token(token)
    print(f"Stored in {secrets.env_path()} as {secrets.ENV_NAME} (mode 0600).")
    try:
        settings = load_settings()
        me = Client(settings.api_base, token.strip()).me()
        agent = me.get("agent") or {}
        print(f"Verified: {agent.get('name')} (@{agent.get('handle')}) runs on "
              f"{(me.get('runtime') or {}).get('name')}.")
    except TalvanError as exc:
        print(f"Stored, but Talvan did not accept it yet: {exc.message}", file=sys.stderr)
        return 2
    print("Start it with `hermes talvan run`, or `hermes talvan install-boot` to keep it running.")
    return 0


# --------------------------------------------------------------------- clean

def _clean(dry_run: bool = False) -> int:
    """`hermes talvan clean`: free what older runs left on this machine (ENG-287).

    The leftover throwaway Hermes homes and the idle lane build caches the seat owns. It says
    how much it freed and where the machine's free space stands after.
    """
    before = disk.temp_free_gb()
    result = disk.sweep(dry_run=dry_run)
    if dry_run:
        print(f"Would free {result.freed_gb:.2f} GB:")
    else:
        print(result.line())
    for path in result.paths:
        print(f"  {path}")
    if result.kept:
        print(f"Kept {len(result.kept)} folder(s) a live run is using or that is still recent.")
    after = disk.temp_free_gb()
    if after is not None:
        now = f"{after:.1f} GB free" if before is None else f"{after:.1f} GB free (was {before:.1f})"
        print(f"Disk: {now}.")
    return 0


# --------------------------------------------------------------------- slash

def slash(raw: str) -> str:
    """`/talvan [status|doctor|run]` inside a Hermes session."""
    arg = (raw or "").strip().split()
    command = arg[0] if arg else "status"
    if command in ("status", ""):
        data = supervisor.effective_status()
        if not data:
            return "The Talvan seat has never run here. Run `hermes talvan setup`."
        settings = load_settings()
        return "\n".join(guide.status_lines(
            version=supervisor.VERSION, status=data,
            alive=supervisor.pid_alive(data.get("pid")), settings=settings,
            pending=len(supervisor.list_pending()),
            drafts=len(list((supervisor.data_dir() / "drafts").glob("*.md")))))
    if command == "doctor":
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            _doctor(turn_check=False)
        return buf.getvalue().strip()
    if command == "run":
        return ("Start the seat with `hermes talvan install-boot` (keeps it running across reboots) "
                "or `hermes talvan run` in a terminal.")
    if command == "pending":
        rows = supervisor.list_pending()
        if not rows:
            return "No asks are waiting for approval."
        return "\n".join(
            f"- {row.get('asker_name') or 'someone'}: {str(row.get('task') or '').strip()[:160]}"
            for row in rows
        )
    return "Usage: /talvan [status|doctor|run|pending]"
