"""What a person sees: the status panel and the setup words, kept out of the argument parser.

The CLI's job is to answer three questions before a person has read any documentation:

  is it running?  who can talk to it?  what needs me?

Everything here is pure so the tests can pin the sentences without a socket or a TTY.
"""

from __future__ import annotations

from .config import Settings


def _short(text: object, limit: int = 90) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _when(value: object) -> str:
    """An ISO timestamp as the minutes a person reads: ``2026-12-14 16:20``."""
    text = str(value or "").strip()
    if len(text) >= 16 and text[4] == "-" and text[10] in "T ":
        return f"{text[:10]} {text[11:16]}"
    return ""


def who_can_ask(settings: Settings) -> str:
    """One line a person understands; no 'gate', no 'personal_agent'."""
    if not settings.personal_agent:
        return "anyone in Talvan — the owner rule is off"
    if str(settings.owner_id or "").strip():
        return f"only you ({settings.owner_id})"
    if str(settings.owner_names or "").strip():
        return f"only you, matched by name ({settings.owner_names}) — pin the id with setup"
    return "nobody — no owner is set, so nothing runs (run `hermes talvan setup`)"


def other_people(settings: Settings) -> str:
    if not settings.personal_agent:
        return "can ask it directly; turn the owner rule on in `hermes talvan setup`"
    if settings.release_mode == "draft":
        return "must be approved by you in Talvan; their replies stay held for you"
    return "are refused; only you can use it"


def status_lines(*, version: str, status: dict, alive: bool, settings: Settings,
                 pending: int = 0, drafts: int = 0, verbose: bool = False) -> list[str]:
    lines = [f"Talvan Connect {version}", ""]
    if not status:
        lines += [
            "Not set up yet.",
            "Next: hermes talvan setup",
        ]
        return lines

    state = str(status.get("state") or "unknown")
    pid = status.get("pid")
    if not alive:
        when = _when(status.get("stopped_at"))
        if pid or when:
            lines.append(f"Stopped at {when}. The seat is not running." if when
                         else "Stopped — the seat is not running.")
        else:
            lines.append("Stopped.")
        # A stale `idle` or `working` on disk is not a state a stopped seat is in; the
        # reader is told the seat stopped, and only a real reason (refused, no token) is kept.
        if state in ("paused", "refused", "no_token", "error"):
            lines.append(f"Last state: {state}")
        lines += ["", "Start it: hermes talvan start"]
    else:
        if state == "working":
            task = _short(status.get("task"), 70)
            step = status.get("steps")
            lines.append("Running — working" + (f" on “{task}”" if task else "")
                         + (f", step {step}" if step else "") + ".")
        elif state == "idle":
            lines.append("Running — idle. You can message it in Talvan.")
        else:
            lines.append(f"Running — {state}.")
        active = status.get("active") or []
        if len(active) > 1:
            lines.append(f"{len(active)} runs at once (up to {status.get('concurrency') or '?'}).")
        running_version = str(status.get("version") or "")
        if running_version and running_version != version:
            lines.append(
                f"  Version        running {running_version}, installed {version} — it restarts "
                "when the current run finishes")
        pending_version = str(status.get("update_pending") or "")
        if pending_version:
            lines.append(
                f"  Update         {pending_version} is installed; it applies when the "
                "current run finishes")
        lines.append("")
        lines.append(f"  Who can ask    {who_can_ask(settings)}")
        lines.append(f"  Other people   {other_people(settings)}")
        needs = []
        if drafts:
            needs.append(f"{drafts} held repl{'y' if drafts == 1 else 'ies'}")
        if pending:
            needs.append(f"{pending} ask{'s' if pending != 1 else ''} waiting")
        lines.append(f"  Needs you      {', '.join(needs) if needs else 'nothing right now'}")
        if status.get("last_error"):
            lines.append(f"  Last error     {_short(status['last_error'], 110)}")
        lines.append("")
        if drafts:
            lines.append("Next: hermes talvan drafts")
        elif pending:
            lines.append("Next: hermes talvan pending")
        elif not settings.personal_agent:
            lines.append("Next: hermes talvan setup    (turn on the owner rule)")
        else:
            lines.append("Next: message it in Talvan, or `hermes talvan ask -p \"…\"`")

    if verbose:
        lines.append("")
        for key in ("pid", "agent", "run", "session", "last_wake_at", "last_step_at",
                    "last_heartbeat_at", "turns", "steps", "token_source", "api_base"):
            value = status.get(key)
            if value not in (None, "", 0):
                lines.append(f"  {key:18} {value}")
        for row in status.get("active") or []:
            lines.append(f"  active             {row.get('run') or '?'} {_short(row.get('task'), 60)}")
    return lines

