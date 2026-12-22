"""What a person sees: the status panel and the setup words, kept out of the argument parser.

The CLI's job is to answer three questions before a person has read any documentation:

  is it running?  who can talk to it?  what needs me?

Everything here is pure so the tests can pin the sentences without a socket or a TTY.
"""

from __future__ import annotations

from typing import Optional

from .config import Settings


def _short(text: object, limit: int = 90) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def when(stamp: object) -> str:
    """An ISO time from the status file as a person reads it, in their own timezone.

    A stopped seat is only useful if the line says when, so this is the one place that turns
    the file's UTC stamps into "at 21:22 on 11 Dec" (ENG-105).
    """
    from datetime import datetime, timezone

    text = str(stamp or "").strip()
    if not text:
        return ""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone()
    return local.strftime("at %H:%M on ") + local.strftime("%d %b").lstrip("0")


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


def dead_thread_label(entry: dict) -> str:
    """One dead thread, named by its id, or by the run when the turn never got an id."""
    thread = str(entry.get("id") or "").strip()
    if thread:
        return _short(thread, 40)
    run = str(entry.get("run") or "").strip()
    return f"run {_short(run, 36)}" if run else "an unnamed thread"


def dead_thread_line(status: dict) -> str:
    """`degraded: N stalled threads (id, id)`, or empty when nothing has stalled.

    A seat that lost a thread is not idle: it is degraded, and the ids are how a person finds
    what it was working on.
    """
    dead = [e for e in status.get("dead") or [] if isinstance(e, dict)]
    if not dead:
        return ""
    count = len(dead)
    names = ", ".join(dead_thread_label(entry) for entry in dead[:5])
    if count > 5:
        names += f", +{count - 5} more"
    return f"degraded: {count} stalled thread{'s' if count != 1 else ''} ({names})"


def owner_first_name(settings: Settings) -> str:
    """How the panel names the person the list waits on: a configured first name, else the
    first word of the owner names, else "you"."""
    display = str(getattr(settings, "owner_display_name", "") or "").strip()
    if display:
        return display
    names = str(getattr(settings, "owner_names", "") or "").strip()
    if names:
        return names.split(",")[0].strip().split()[0]
    return "you"


def group_of(row: dict) -> str:
    """A Needs-you row's group: the server's when it sends one, else mapped from the kind.

    The fallback mirrors ``web/shared/lib/needs-you.ts`` ``groupOf``, so an older Talvan that
    has not sent ``group`` yet lands in the same three groups: a door spends, sends, deletes or
    goes public; a review waits on the person's words; a stuck run waits on one button.
    """
    group = str(row.get("group") or "").strip().lower()
    if group in ("door", "review", "stuck"):
        return group
    kind = str(row.get("kind") or "")
    if (kind in ("agents.approval", "agents.ship_gate", "support.ticket")
            or (kind.startswith("tracker") and "change" in kind)):
        return "door"
    if (kind == "support.conversation"
            or any(word in kind for word in ("brief", "review", "question"))):
        return "review"
    if any(word in kind for word in ("stall", "failed_start", "conflict")):
        return "stuck"
    return "review"


def waiting_summary(rows: object) -> dict:
    """The Needs-you rows as the numbers status shows: one count per group, and the first row
    (the one to act on) as its title and why."""
    items = ([row for row in rows if isinstance(row, dict)]
             if isinstance(rows, (list, tuple)) else [])
    counts = {"door": 0, "review": 0, "stuck": 0}
    for row in items:
        counts[group_of(row)] += 1
    out: dict = {
        "total": len(items),
        "doors": counts["door"],
        "reviews": counts["review"],
        "stuck": counts["stuck"],
    }
    if items:
        top = items[0]
        out["top"] = {"title": _short(top.get("title"), 90), "why": _short(top.get("why"), 90)}
    return out


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def waiting_lines(waiting: Optional[dict], owner: str = "you") -> list[str]:
    """The one Needs-you list on the status panel: counts by group, and the one item to act on."""
    if not waiting:
        return []
    total = int(waiting.get("total") or 0)
    if total == 0:
        return ["  Nothing is waiting on you."]
    lines = [
        f"  Waiting on {owner}: {total} "
        f"({_count(int(waiting.get('doors') or 0), 'door')}, "
        f"{_count(int(waiting.get('reviews') or 0), 'review')}, "
        f"{_count(int(waiting.get('stuck') or 0), 'stuck')})"
    ]
    top = waiting.get("top")
    if isinstance(top, dict):
        said = " — ".join(part for part in (_short(top.get("title"), 60),
                                            _short(top.get("why"), 60)) if part)
        if said:
            lines.append("    " + _short(said, 110))
    return lines


def status_lines(*, version: str, status: dict, alive: bool, settings: Settings,
                 pending: int = 0, drafts: int = 0, verbose: bool = False,
                 waiting: Optional[dict] = None) -> list[str]:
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
        lines.append("Stopped — the seat is not running." if pid else "Stopped.")
        stopped = when(status.get("stopped_at"))
        reason = _short(status.get("stop_reason"), 110)
        if stopped and reason:
            lines.append(f"  Stopped {stopped}: {reason}.")
        elif stopped:
            lines.append(f"  Stopped {stopped}.")
        elif state and state != "unknown":
            lines.append(f"Last state: {state}")
        degraded = dead_thread_line(status)
        if degraded:
            lines.append(_short(degraded.capitalize(), 110))
        lines += waiting_lines(waiting, owner_first_name(settings))
        lines += ["", "Start it: hermes talvan start"]
    else:
        degraded = dead_thread_line(status)
        if state == "working":
            task = _short(status.get("task"), 70)
            step = status.get("steps")
            lines.append("Running — working" + (f" on “{task}”" if task else "")
                         + (f", step {step}" if step else "") + ".")
            if degraded:
                lines.append(f"  {degraded}")
        elif state == "degraded" or (state == "idle" and degraded):
            lines.append(f"Running — {degraded or 'degraded'}.")
        elif state == "idle":
            lines.append("Running — idle. You can message it in Talvan.")
        else:
            lines.append(f"Running — {state}.")
        if status.get("update_pending"):
            onto = (status.get("update_pending") or {}).get("to_version") or "the new code"
            lines.append(f"  Update waiting  {onto} is applied when the run in flight ends")
        active = status.get("active") or []
        if len(active) > 1:
            lines.append(f"{len(active)} runs at once (up to {status.get('concurrency') or '?'}).")
        running_version = str(status.get("version") or "")
        if running_version and running_version != version:
            lines.append(
                f"  Version        running {running_version}, installed {version} — restart when idle")
        lines.append("")
        lines.append(f"  Who can ask    {who_can_ask(settings)}")
        lines.append(f"  Other people   {other_people(settings)}")
        needs = []
        if drafts:
            needs.append(f"{drafts} held repl{'y' if drafts == 1 else 'ies'}")
        if pending:
            needs.append(f"{pending} ask{'s' if pending != 1 else ''} waiting")
        lines.append(f"  Needs you      {', '.join(needs) if needs else 'nothing right now'}")
        lines += waiting_lines(waiting, owner_first_name(settings))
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
        for entry in status.get("dead") or []:
            lines.append(f"  dead               {dead_thread_label(entry)} "
                         f"{entry.get('reason') or 'stalled'} {entry.get('at') or ''}"
                         f"  (run {entry.get('run') or '?'})")
    return lines

