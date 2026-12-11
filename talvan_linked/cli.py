"""`hermes talvan ...` and `/talvan` — the human side of the seat."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time

from . import boot, secrets, supervisor
from .config import load_settings
from .protocol import Client, Refused, TalvanError

COMMANDS = ("status", "doctor", "run", "token", "install-boot", "uninstall-boot", "boot", "logs",
            "runs", "receipt", "pending", "events", "ask", "drafts")


def setup(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("command", nargs="?", default="status", choices=COMMANDS,
                        help="status (default) · doctor · run · token · install-boot · uninstall-boot · boot · logs · runs · receipt · pending · events · ask · drafts")
    parser.add_argument("--once", action="store_true", help="run: claim at most one wake, then exit")
    parser.add_argument("--wait", type=int, default=None, help="run: long-poll seconds (default 25)")
    parser.add_argument("--verbose", "-v", action="store_true", help="run: debug logging")
    parser.add_argument("--stdin", action="store_true", help="token: read the token from stdin")
    parser.add_argument("--show", action="store_true", help="token: report where the token is stored")
    parser.add_argument("--lines", "-n", type=int, default=40, help="logs/events: how many lines")
    parser.add_argument("--turn-check", action="store_true", help="doctor: run a tiny Hermes turn to prove the model path")
    parser.add_argument("--json", action="store_true", help="doctor: print the report as JSON, for a bug report")
    parser.add_argument("--clear", action="store_true", help="pending: forget every queued ask")
    parser.add_argument("--prompt", "-p", default="", help="ask: what the seat should do")
    parser.add_argument("--product", default="", help="ask: tracker, chat, crm or support")
    parser.add_argument("--label", default="", help="ask: how the ask reads on the session page")
    parser.add_argument("--id", default="", help="drafts: print one draft by the id `drafts` shows")
    parser.add_argument("--run", default="", help="receipt: the run (agr_…) or session (ags_…) to read back")


def handle(args: argparse.Namespace) -> int:
    command = getattr(args, "command", "status") or "status"
    try:
        if command == "status":
            return _status()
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

def _status() -> int:
    data = supervisor.read_status()
    if not data:
        print("The Talvan seat has never run on this machine.\n"
              "  hermes talvan token        store the tvr_ token\n"
              "  hermes talvan install-boot start it on boot")
        return 0
    alive = supervisor.pid_alive(data.get("pid"))
    state = data.get("state") or "?"
    print(f"Talvan seat: {state}" + ("" if alive else " (process not running)"))
    for key in ("pid", "agent", "task", "run", "session", "last_wake_at", "last_step_at",
                "last_heartbeat_at", "concurrency", "turns", "steps", "heartbeats",
                "token_source", "api_base"):
        value = data.get(key)
        if value not in (None, "", 0):
            print(f"  {key:18} {value}")
    active = data.get("active") or []
    if len(active) > 1:
        print(f"  active runs        {len(active)}")
        for row in active:
            task = str(row.get("task") or "")[:64]
            print(f"    {(row.get('run') or '?'):18} {task}")
    if data.get("last_error"):
        print(f"  last_error         {data['last_error']}")
    settings = load_settings()
    if settings.personal_agent:
        owner = settings.owner_id or f"names: {settings.owner_names or '(none — nothing can be verified)'}"
        print(f"  personal agent     on; owner {owner}")
        door = settings.draft_for or "nobody (add an id or name to draft_for)"
        print(f"  asked by others    {settings.release_mode}; may run: {door}")
        if settings.release_mode == "draft" and settings.draft_for:
            held = len(list((supervisor.data_dir() / "drafts").glob("*.md")))
            print(f"  held replies       {held} — `hermes talvan drafts`")
    waiting = supervisor.list_pending()
    if waiting:
        print(f"  asks waiting       {len(waiting)} — `hermes talvan pending`")
    b = boot.status()
    print(f"  boot agent         {b['state']}, loaded={b['loaded']}, pid={b['pid']}"
          + ("" if b["installed"] else "  (plist not installed)"))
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
        print("No asks are waiting for approval.")
        return 0
    for row in rows:
        print(f"- {row.get('at') or '?'}  {row.get('asker_name') or row.get('asker_id') or 'someone'}: "
              f"{str(row.get('task') or '').strip()[:200]}")
        print(f"    run {row.get('run')}  session {row.get('session')}  reason: {row.get('reason')}")
    print("\nAsk the seat yourself to approve one, or `hermes talvan pending --clear` to forget them.")
    return 0


def _drafts(one: str = "") -> int:
    """Replies the seat wrote to someone other than the owner and did not release (ENG-51).

    Each draft is a file with its asker, its labels and the reason it was held. `--id` prints one
    in full so the owner can read it, send it, or turn the hold into a standing grant.
    """
    folder = supervisor.data_dir() / "drafts"
    files = sorted(folder.glob("*.md")) if folder.is_dir() else []
    if not files:
        print("No held drafts. The seat writes one when it holds a reply to someone else.")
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
    print("\n`hermes talvan drafts --id <stem>` prints one in full.")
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
            "files and memory. Set it (with owner_id) unless this seat is meant for a whole team.")
    elif not settings.owner_id and not settings.owner_names:
        warnings.append(
            "personal_agent is on but no owner is configured: the gate fails closed, so every "
            "non-owner wake is refused and nothing runs. Set owner_id.")
    elif not settings.owner_id:
        warnings.append(
            "owner_id is empty: the gate is matching display names, which anyone can set. Pin "
            "owner_id from `hermes talvan events -n 5`.")
    if settings.release_mode == "draft" and not settings.draft_for:
        warnings.append(
            "release_mode is draft but draft_for is empty: draft mode is on and closed, so no "
            "non-owner ask can wake the seat.")
    if not settings.personal_agent and settings.release_mode == "draft":
        warnings.append(
            "release_mode is draft but personal_agent is off: the owner gate is not running, so "
            "draft mode never applies.")
    return warnings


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

    status = supervisor.read_status()
    alive = supervisor.pid_alive(status.get("pid"))
    report["supervisor"] = {"running": bool(alive), "pid": status.get("pid"),
                            "state": status.get("state", "never started"),
                            "concurrency": status.get("concurrency"),
                            "active": status.get("active") or []}
    b = boot.status()
    report["boot"] = {"state": b["state"], "loaded": b["loaded"], "pid": b["pid"],
                      "installed": b["installed"]}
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
    b = report["boot"]
    print(f"Boot agent      {b['state']}, loaded={b['loaded']}, pid={b['pid']}"
          + ("" if b["installed"] else "  (plist not installed)"))
    for warning in report["warnings"]:
        print(f"Warning         {warning}")
    print()
    print("OK" if report["problems"] == 0 else f"{report['problems']} problem(s) above")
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
                "waiting", "idle", "working"):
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


# --------------------------------------------------------------------- slash

def slash(raw: str) -> str:
    """`/talvan [status|doctor|run]` inside a Hermes session."""
    arg = (raw or "").strip().split()
    command = arg[0] if arg else "status"
    if command in ("status", ""):
        data = supervisor.read_status()
        if not data:
            return "The Talvan seat has never run here. `hermes talvan token` then `hermes talvan install-boot`."
        alive = supervisor.pid_alive(data.get("pid"))
        return (f"Talvan seat: {data.get('state')}"
                + (f" (pid {data.get('pid')})" if alive else " (not running)")
                + (f"\nrun: {data.get('run')}  task: {data.get('task')}" if data.get("run") else "")
                + (f"\nlast wake: {data.get('last_wake_at')}  steps: {data.get('steps')}" if data.get("last_wake_at") else "")
                + (f"\nlast error: {data.get('last_error')}" if data.get("last_error") else ""))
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
