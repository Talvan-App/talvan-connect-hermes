"""The supervisor: one long-poll, one heartbeat, one Hermes turn per wake.

Shape (docs/ai-agents-linked-runtime.md):

    loop:
      POST /work {wait_seconds:25}         -> 200 {run, wake} | 204 nothing due
      on a wake: GET /runs/{run}           -> context, transcript, tools, pending_calls
                 (resume committed-but-unrun calls first, if any)
      while not done:
          run a Hermes turn
          POST /runs/{run}/steps {step, text, calls}
          done? end.  not done? re-read the context and go again.
      POST /runs/{run}/end                 -> give the run back

A heartbeat thread renews the 90 s lease every 25 s while the turn is thinking,
and is also how a person's stop/steer reaches this process.

One long-poll per runtime is a server rule ("a second is 204, not a queue"), so a
flock makes a second supervisor on this machine impossible; it exits quietly
instead of fighting the first for work.

Two things a stop must never do (ENG-105): take a turn away from a model that was
about to answer, and leave the run reading as finished when it wrote nothing. A stop
gives the run in flight up to ``stop_grace_seconds`` to land its step; if it cannot,
the run is ended with a plain reason. And when the code on disk changes, the seat
writes it down as pending, keeps driving on the modules it loaded, and re-execs onto
the new files only once no run is in flight — nothing else restarts it.
"""

from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Optional

from . import prompt as prompt_mod
from . import release as release_mod
from . import disk
from . import thinking
from . import update as update_mod
from . import workspace as workspace_mod
from .config import PLUGIN_ID, Settings, load_settings
from .hermes_turn import (DEFAULT_TIMEOUT, TurnError, TurnResult, rename_session, run_turn)
from . import notes
from .protocol import Client, Paused, Refused, RunClosed, TalvanError, Transient
from . import secrets
from . import __version__

VERSION = __version__
log = logging.getLogger("talvan-linked-seat")

# What the person reads when a turn ends with nothing to post. An empty step is what Talvan
# renders as "The model gave no answer" with the run failed, which tells the person nothing and
# blames the model for what is usually a restart of the gateway mid-turn.
EMPTY_ANSWER_TEXT = (
    "That turn ended with an empty message, so nothing was reported as done. Nothing on this "
    "machine was lost; the work already written to disk is there. Ask again and I'll pick it up."
)
UNREADABLE_BLOCK_TEXT = (
    "I tried to ask Talvan to act, but the block holding those calls could not be read twice in "
    "a row, so nothing was sent. The work itself stands; ask again and I'll retry the ask."
)
# Time kept after the drain for cancelled run threads to write their ending and for the status
# to settle. One deadline is armed when a stop is asked for: drain gets what is left before
# this reserve, join gets what is left after, so the whole stop stays under launchd's 30 s
# ExitTimeOut (ENG-105).
STOP_JOIN_SECONDS = 5.0

# How long the seat waits between tries while the Hermes gateway is restarting (ENG-294). The
# gateway drains a pending update for up to 30 minutes; a short first wait catches a quick
# restart and the backoff keeps a long drain from spawning a child every few seconds.
GATEWAY_RETRY_SECONDS = 5.0
GATEWAY_RETRY_MAX = 30.0
GATEWAY_WAIT_POLL = 0.25


@dataclass
class Turn:
    """One turn's answer, and what the seat says about how it ran."""

    answer: prompt_mod.Answer
    report: thinking.StepReport = field(default_factory=thinking.StepReport)

    @property
    def text(self) -> str:
        return self.answer.text

    @property
    def calls(self) -> list:
        return self.answer.calls


class OrderExhausted(TurnError):
    """Every model Talvan named failed. The run ends with the last one's error, prefixed by every
    model that was left and why, and ``report`` is what the seat says about the step that posts
    the work it had done."""

    def __init__(self, exc: TurnError, report: thinking.StepReport,
                 switches: Optional[list] = None):
        left = " ".join(switch.line() for switch in (switches or []))
        super().__init__(f"{left} {exc}".strip() if left else str(exc), stderr=exc.stderr,
                         code=exc.code, partial=exc.partial, kind=exc.kind, minutes=exc.minutes,
                         usage=exc.usage)
        self.report = report


def _model_error(exc: TurnError) -> Optional[str]:
    """The ``model_error`` to send when a turn was lost to the model rather than to a person.

    Talvan reads it as "this ending is a model failure" and never records the run as answered
    (ENG-109). A stop a person or the seat itself asked for is not a model failure.
    """
    return str(exc) if exc.kind in ("failed", "no_result", "stalled") else None


def _model_reason(exc: TurnError) -> str:
    """Why a model was left, as one of Talvan's codes.

    Empty when the seat stopped the turn itself (a cancel, the ceiling) or Hermes would not
    start: there is no model to blame, so the run ends saying why instead of moving on. A stall
    never reaches here: the thread it was on is dead, so ``think`` ends the run instead of
    handing it to the next model (ENG-128).
    """
    if exc.kind in ("no_result", "failed"):
        # Read the ledger's ``failure`` field first, then the turn error, then stderr.
        return thinking.reason_for(str(exc), exc.stderr, ledger=exc.usage)
    return ""


STALLED_TEXT = (
    "The thread stopped making progress for {minutes}, so the seat stopped it. The work already "
    "done is above; ask again and it starts on a fresh thread."
)


def _minutes_word(minutes: int) -> str:
    count = max(1, int(minutes or 0))
    return f"{count} minute" if count == 1 else f"{count} minutes"


def _stalled_error(exc: TurnError) -> TurnError:
    """A stall said in plain words, for the person reading the step.

    The thread and model ids stay in the status file and the event record; the sentence posted
    to the run names neither, because a person cannot act on either.
    """
    return TurnError(STALLED_TEXT.format(minutes=_minutes_word(exc.minutes)),
                     stderr=exc.stderr, code=exc.code, partial=exc.partial, kind="stalled",
                     minutes=exc.minutes, usage=exc.usage, session_id=exc.session_id)


# --------------------------------------------------------------------------- paths

def data_dir() -> Path:
    try:
        from plugins.plugin_storage import plugin_data_dir  # type: ignore

        return Path(plugin_data_dir(PLUGIN_ID))
    except Exception:
        path = secrets.hermes_home() / "plugin-data" / PLUGIN_ID
        path.mkdir(parents=True, exist_ok=True)
        return path


def status_path() -> Path:
    return data_dir() / "status.json"


def lock_path() -> Path:
    return data_dir() / "supervisor.lock"


def log_path() -> Path:
    return data_dir() / "talvan-seat.log"


def configure_logging(verbose: bool = False) -> None:
    if getattr(configure_logging, "_done", False):
        return
    directory = data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handler = RotatingFileHandler(log_path(), maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(formatter)
    log.addHandler(handler)
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    stream.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.addHandler(stream)
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.propagate = False
    configure_logging._done = True  # type: ignore[attr-defined]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- the seat's own record

def events_path() -> Path:
    return data_dir() / "events.jsonl"


# One backup is enough for support: `events -n` reads the live file, and an operator
# who needs yesterday still has events.jsonl.1. The cap keeps a seat that runs for
# months from filling a disk with its own bookkeeping.
_EVENTS_MAX_BYTES = 2_000_000
_EVENTS_LOCK = threading.Lock()


def events_max_bytes() -> int:
    try:
        return max(1024, int(os.environ.get("TALVAN_EVENTS_MAX") or _EVENTS_MAX_BYTES))
    except ValueError:
        return _EVENTS_MAX_BYTES


def record(kind: str, **fields: Any) -> None:
    """Append one event to ``events.jsonl``, rotating it once past the cap.

    The log rotates and most of its lines carry no run id, and Talvan's answer to a step (results,
    approvals, changes, budget) is received here and then dropped. This file is the durable per-run
    record that answers "what happened, and what did Talvan do with it" without calling Talvan.
    """
    row = {"at": now_iso(), "kind": kind, **fields}
    with _EVENTS_LOCK:
        try:
            path = events_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if path.stat().st_size >= events_max_bytes():
                    os.replace(path, path.with_name(path.name + ".1"))
            except OSError:
                pass
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        except (OSError, TypeError, ValueError):
            pass  # a record is never worth failing a run for


def read_events(limit: int = 200) -> list[dict]:
    try:
        lines = events_path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict] = []
    for line in lines[-max(1, int(limit)):]:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def pending_dir() -> Path:
    return data_dir() / "pending"


def write_pending(run: str, row: dict) -> Path:
    path = pending_dir() / f"{run}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path


def list_pending() -> list[dict]:
    out: list[dict] = []
    try:
        files = sorted(pending_dir().glob("*.json"))
    except OSError:
        return out
    for path in files:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(row, dict):
            row.setdefault("run", path.stem)
            out.append(row)
    return out


def clear_pending() -> int:
    try:
        files = list(pending_dir().glob("*.json"))
    except OSError:
        return 0
    for path in files:
        try:
            path.unlink()
        except OSError:
            pass
    return len(files)


def notify_owner(title: str, message: str) -> None:
    """A local desktop notification. Best effort: the record on disk is the reliable channel."""
    if sys.platform != "darwin" or os.environ.get("TALVAN_NO_NOTIFY"):
        return
    script = (f"display notification {json.dumps(message[:200])} "
              f"with title {json.dumps(title[:80])}")
    try:
        subprocess.run(["osascript", "-e", script], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def owner_refusal(settings: Settings, ctx: dict) -> Optional[dict]:
    """Why this wake must not run, or ``None`` when it may.

    A personal seat holds the owner's files, memory and shell. Talvan fences other people's words
    as data and gates its own tools, but it cannot gate tools it never sees: the seat's terminal,
    files and memory are outside its reach. So the gate lives here, and it fails closed: a personal
    seat with no owner configured runs nothing.

    ``owner_id`` is the hard gate. ``owner_names`` is the fallback while the id is unknown; it
    trusts Talvan display names, so a wake matched only by name is reported as such.
    """
    if not getattr(settings, "personal_agent", False):
        return None
    owner = str(getattr(settings, "owner_id", "") or "").strip()
    names = [n.strip().casefold() for n in str(getattr(settings, "owner_names", "") or "").split(",") if n.strip()]
    if not owner and not names:
        return {"reason": "personal_agent is on and no owner is configured; nothing can be verified"}
    asker = ctx.get("asker") or {}
    asker_id = str(asker.get("id") or "").strip()
    asker_name = str(asker.get("name") or "").strip()
    if owner and asker_id and asker_id == owner:
        return None
    if not owner and names and asker_name.casefold() in names:
        return None
    held = ctx.get("ask_held")
    return {
        "reason": ("the owner has not approved this ask" if held is True
                   else "asked by someone other than the owner"),
        "asker_id": asker_id,
        "asker_name": asker_name,
    }


def guest_draft_allowed(settings: Settings, ctx: dict) -> bool:
    """May this wake run at all? The owner always may; anyone else needs the owner's approval.

    Talvan holds a non-owner ask (`ask_held`) and starts a run only after the seat's owner
    approves it (ENG-35). The seat checks that flag itself: a run that arrives held must not
    run, whatever the local settings say, because a malicious message must not reach the
    machine before the owner has seen it.

    `release_mode: draft` is still required for a non-owner ask to be accepted at all;
    `release_mode: refuse` is a hard local block, even after an approval. `draft_for` is only
    a fallback for a Talvan that does not send `ask_held` (older builds), so it cannot widen
    what the server's approval already narrowed.
    """
    if not getattr(settings, "personal_agent", False):
        return True
    if owner_match(settings, ctx) in ("id", "name"):
        return True
    if not (str(getattr(settings, "owner_id", "") or "").strip()
            or str(getattr(settings, "owner_names", "") or "").strip()):
        return False  # no owner to approve anything: fail closed
    if getattr(settings, "release_mode", "refuse") != "draft":
        return False
    held = ctx.get("ask_held")
    if held is True:
        return False
    if held is False:
        return True  # the owner approved this ask in Talvan
    return _draft_for_matches(settings, ctx)


def _draft_for_matches(settings: Settings, ctx: dict) -> bool:
    """The pre-approval fallback: an explicit list for a server that sends no `ask_held`."""
    who = str(getattr(settings, "draft_for", "") or "").strip()
    if not who:
        return False
    if "*" in [p.strip() for p in who.split(",")]:
        return True
    asker = ctx.get("asker") or {}
    asker_id = str(asker.get("id") or "").strip()
    asker_name = str(asker.get("name") or "").strip().casefold()
    for part in who.split(","):
        part = part.strip()
        if part and (part == asker_id or part.casefold() == asker_name):
            return True
    return False


def owner_match(settings: Settings, ctx: dict) -> str:
    """How the asker was verified: ``id``, ``name``, ``off`` (not a personal seat) or ``none``."""
    if not getattr(settings, "personal_agent", False):
        return "off"
    asker = ctx.get("asker") or {}
    owner = str(getattr(settings, "owner_id", "") or "").strip()
    if owner and str(asker.get("id") or "").strip() == owner:
        return "id"
    names = [n.strip().casefold() for n in str(getattr(settings, "owner_names", "") or "").split(",") if n.strip()]
    if names and str(asker.get("name") or "").strip().casefold() in names:
        return "name"
    return "none"


_REF_KEYS = ("identifier", "id", "approval_id", "session_id", "proposed", "status")


def _refs(output: Any) -> dict:
    """The handles a write returned (issue identifier, comment id, approval id, session id), so a
    reader never has to parse them out of the truncated output or open a browser to find them."""
    if not isinstance(output, dict):
        return {}
    refs: dict[str, Any] = {}
    for k in _REF_KEYS:
        if output.get(k) is not None and not isinstance(output.get(k), (dict, list)):
            refs[k] = output[k]
    for key in ("issue", "comment", "agent"):
        sub = output.get(key)
        if isinstance(sub, dict):
            for k in ("identifier", "id", "handle"):
                if sub.get(k) is not None:
                    refs[f"{key}.{k}"] = sub[k]
    return refs


def _slim_results(results: Any) -> list[dict]:
    """Talvan's answer to a step, small enough to keep: what ran, whether it worked, why not."""
    out: list[dict] = []
    for row in results or []:
        if not isinstance(row, dict):
            continue
        output = row.get("output")
        if output is None:
            text = None
        else:
            try:
                text = json.dumps(output, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                text = str(output)
        out.append({
            "call_id": row.get("call_id"),
            "name": row.get("name"),
            "ok": row.get("ok"),
            "error": row.get("error"),
            "refs": _refs(output),
            "output": None if text is None else text[:500],
        })
    return out


def _error_line(exc: BaseException) -> str:
    """One readable line for the status file, not a Cloudflare JSON body.

    `502 Error 502: Bad gateway` tells a person what happened; the full body stays in
    the log, where a maintainer can read it.
    """
    status = getattr(exc, "status", None)
    body = str(getattr(exc, "body", "") or "")
    title = ""
    if body.startswith("{"):
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                title = str(data.get("title") or data.get("error") or data.get("detail") or "")
        except ValueError:
            pass
    line = (title or str(getattr(exc, "message", exc))).strip().splitlines()[0][:160]
    if status and str(status) not in line:
        line = f"{status} {line}"
    return line or "Talvan did not answer"


# --------------------------------------------------------------------------- status

class Status:
    """The status file, written by every run thread and read by `hermes talvan status`.

    Several runs update it at once, so every read-modify-write is under a lock. `active`
    lists the runs being driven now; `run`/`session`/`task` name the newest one so the
    single-run status lines older builds and scripts read keep working.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.data: dict[str, Any] = {
            "plugin": PLUGIN_ID,
            "version": VERSION,
            "state": "starting",
            "pid": os.getpid(),
            "run": None,
            "session": None,
            "task": None,
            "agent": None,
            "api_base": None,
            "token_source": None,
            "concurrency": None,
            "active": [],
            "started_at": now_iso(),
            "updated_at": now_iso(),
            "last_wake_at": None,
            "last_step_at": None,
            "last_heartbeat_at": None,
            "last_progress": None,
            "last_error": None,
            "consecutive_errors": 0,
            "session_state": None,
            # The thread (a Hermes session) this seat is working on now, when it has one. A dead
            # thread is never attached to again, so this is cleared when its thread stops.
            "attached": None,
            # Threads that stopped making progress: {id, run, at, reason, minutes, model}. They
            # stay here until the seat restarts, so a degraded pool reads as degraded rather
            # than idle, and nothing resumes a thread that is gone.
            "dead": [],
            "turns": 0,
            "steps": 0,
            "heartbeats": 0,
            # ENG-105: how it started, why it went down and when, and an update seen on disk.
            "started_by": None,
            "stopped_at": None,
            "stop_reason": None,
            "update_pending": None,
        }

    def set(self, **values: Any) -> None:
        """Write fields and let the facts settle ``state``.

        A caller that writes ``idle`` is making a claim, not a verdict: after a pause resumes,
        the seat used to go back to ``idle`` while it still held dead threads, so the local line
        and Talvan read quiet while the pool was degraded (ENG-128). Verdicts a person or the
        API made (paused, refused, error, stopped, no_token) are left alone.
        """
        with self._lock:
            self.data.update(values)
            self._settle_state()
            self._touch()

    def bump(self, key: str, n: int = 1) -> None:
        with self._lock:
            self.data[key] = int(self.data.get(key) or 0) + n
            self._touch()

    def begin_run(self, run: str, *, session: Optional[str] = None,
                  task: Optional[str] = None, agent: Optional[str] = None) -> None:
        with self._lock:
            self.data["consecutive_errors"] = 0
            active = [r for r in self.data.get("active", []) if r.get("run") != run]
            active.append({"run": run, "session": session, "task": task, "agent": agent,
                           "state": "working", "waiting": None, "thread": None,
                           "started_at": now_iso(), "last_step_at": None,
                           "last_heartbeat_at": None, "progress": None})
            self.data["active"] = active
            self.data.update(run=run, session=session, task=task, agent=agent,
                             state="working", last_wake_at=now_iso())
            self._touch()

    def update_run(self, run: str, **values: Any) -> None:
        with self._lock:
            for entry in self.data.get("active", []):
                if entry.get("run") == run:
                    entry.update(values)
                    break
            self.data.update(values)
            self._touch()

    def heartbeat(self, run: str, progress: Optional[dict]) -> None:
        with self._lock:
            now = now_iso()
            self.data["last_heartbeat_at"] = now
            self.data["last_progress"] = progress
            self.data["heartbeats"] = int(self.data.get("heartbeats") or 0) + 1
            for entry in self.data.get("active", []):
                if entry.get("run") == run:
                    entry["last_heartbeat_at"] = now
                    entry["progress"] = progress
                    break
            self._touch()

    def end_run(self, run: str) -> None:
        with self._lock:
            active = [r for r in self.data.get("active", []) if r.get("run") != run]
            self.data["active"] = active
            if self.data.get("run") == run:
                last = active[-1] if active else {}
                self.data.update(run=last.get("run"), session=last.get("session"),
                                 task=last.get("task"), agent=last.get("agent"))
            self._settle_state()
            self._touch()

    def waiting_gateway(self, run: str, waiting: bool, why: str = "") -> None:
        """Say a run is waiting for a restarting Hermes gateway, and when it is not.

        The heartbeat keeps the lease alive while nothing can run. Showing the wait in ``state``
        and in the run's own entry makes `hermes talvan status` read `waiting for the gateway`
        instead of a turn that is thinking, and the active list still says which run it is
        (ENG-294).
        """
        with self._lock:
            for entry in self.data.get("active", []):
                if entry.get("run") == run:
                    entry["waiting"] = "the gateway" if waiting else None
                    entry["state"] = "waiting for the gateway" if waiting else "working"
                    if waiting and why:
                        entry["waiting_reason"] = str(why)[:200]
                    elif not waiting:
                        entry.pop("waiting_reason", None)
                    break
            self._settle_state()
            self._touch()

    def _settle_state(self) -> None:
        """The one place ``state`` is decided, so the local line and Talvan read the same thing.

        A seat holding a dead thread is degraded, never idle: that is the state that made the
        issue invisible (the seat read quiet while its threads were failing behind it). Paused,
        refused, error and the rest are a person's or the API's verdict and outrank it, and they
        outrank a run in flight too: a refusal while another run is open is still the reason the
        seat stopped taking work, so ``working`` must not paint over it. When every run in flight
        is waiting for a restarting Hermes gateway, the seat says so instead of `working`.
        """
        if self.data.get("state") in ("starting", "paused", "refused", "error", "stopped",
                                      "no_token"):
            return
        active = self.data.get("active") or []
        if active:
            if all(entry.get("state") == "waiting for the gateway" for entry in active):
                self.data["state"] = "waiting for the gateway"
            else:
                self.data["state"] = "working"
        elif self.data.get("dead"):
            self.data["state"] = "degraded"
        else:
            self.data["state"] = "idle"

    # -- threads ---------------------------------------------------------
    def attach(self, thread: str, run: str = "") -> bool:
        """Say which thread this run is on. A dead thread is refused, so it is never resumed.

        With several runs in flight `attached` names the newest thread a live run is on, while
        each active entry keeps its own ``thread``; a stall in one slot then cannot pretend the
        other slots are unattached.
        """
        thread = str(thread or "")
        if not thread:
            return False
        with self._lock:
            if self.is_dead(thread):
                log.warning("thread %s stopped making progress; not attaching to it again", thread)
                self._recompute_attached()
                self._touch()
                return False
            if run:
                for entry in self.data.get("active", []):
                    if entry.get("run") == run:
                        entry["thread"] = thread
                        break
            self.data["attached"] = thread
            self._touch()
            return True

    def _recompute_attached(self) -> None:
        """Point ``attached`` at the newest thread a live run is on, and never at a dead one."""
        live = [e.get("thread") for e in self.data.get("active", [])
                if e.get("thread") and not self.is_dead(str(e.get("thread")))]
        attached = self.data.get("attached")
        if attached and not self.is_dead(str(attached)):
            return
        self.data["attached"] = live[-1] if live else None

    def is_dead(self, thread: str) -> bool:
        with self._lock:
            return any(entry.get("id") == thread for entry in self.data.get("dead") or [])

    def mark_dead(self, thread: str, *, run: str = "", reason: str = "stalled",
                  minutes: int = 0, model: str = "", detail: str = "") -> dict:
        """Record a thread that stopped making progress, and stop being attached to it.

        The id, the time and the reason stay in the status file: the seat's own line and Talvan
        read the same record, and the next attempt opens a fresh thread instead of resuming this
        one. One entry per thread, newest first.
        """
        entry = {"id": str(thread or ""), "run": str(run or ""), "at": now_iso(),
                 "reason": reason, "minutes": int(minutes or 0), "model": str(model or ""),
                 "detail": str(detail or "")[:200]}
        with self._lock:
            dead = [e for e in self.data.get("dead") or [] if e.get("id") != entry["id"]]
            self.data["dead"] = [entry] + dead
            for active in self.data.get("active", []):
                if active.get("thread") == entry["id"]:
                    active["thread"] = None
            if not entry["id"] or self.data.get("attached") == entry["id"]:
                self._recompute_attached()
            self._settle_state()
            self._touch()
        return entry

    def clear_error(self) -> None:
        """A successful call proves the API is reachable: stop showing an old failure.

        A 502 from the edge is a blip; it must not leave a healthy seat painted red
        until someone restarts it. The full body stays in the log.
        """
        with self._lock:
            self.data["consecutive_errors"] = 0
            if self.data.get("state") == "error":
                self.data["state"] = "idle"
            self.data["last_error"] = None
            self._settle_state()
            self._touch()

    def error(self, line: str, *, threshold: int = 1) -> None:
        """Count a failure; only show it once `threshold` in a row have failed."""
        with self._lock:
            failures = int(self.data.get("consecutive_errors") or 0) + 1
            self.data["consecutive_errors"] = failures
            if failures >= threshold:
                self.data["state"] = "error"
                self.data["last_error"] = line
            self._touch()

    def mark_idle(self) -> None:
        with self._lock:
            self.data["consecutive_errors"] = 0
            self.data["last_error"] = None
            if self.data.get("state") == "error":
                self.data["state"] = "idle"
            if not self.data.get("active") and self.data.get("state") not in (
                    "paused", "refused", "stopped"):
                self.data.update(run=None, session=None, task=None, agent=None)
            self._settle_state()
            self._touch()

    def stop(self, reason: str) -> None:
        """The seat is going down, and says so with the time.

        `idle` written by a process that then ends is indistinguishable from a healthy seat
        that answers nothing, which is exactly what a person saw after an update (ENG-105).
        """
        with self._lock:
            self.data.update(state="stopped", stopped_at=now_iso(),
                             stop_reason=str(reason or "the seat stopped"), run=None,
                             session=None, task=None, active=[])
            self._touch()

    def active_runs(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.data.get("active", [])]

    def _touch(self) -> None:
        self.data["updated_at"] = now_iso()
        self.write()

    def write(self) -> None:
        path = status_path()
        tmp = path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass


def read_status() -> dict:
    try:
        return json.loads(status_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def pid_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except OSError as exc:
        return exc.errno == errno.EPERM
    return True


def effective_status(data: Optional[dict] = None) -> dict:
    """The status file, corrected for a process that is no longer there.

    `state` is only ever written by the process that owns it, so a seat killed outright — a
    plugin swap, a `kill -9` — leaves `idle` behind and a person reads a healthy seat that
    answers nothing. When the pid is gone the state is `stopped`, the time is when the file was
    last written, and the reason says so (ENG-105).
    """
    row = dict(data if data is not None else read_status())
    if not row or pid_alive(row.get("pid")):
        return row
    previous = str(row.get("state") or "")
    if previous != "stopped":
        if previous in ("starting", "waiting", "idle", "unknown", ""):
            reason = "the process ended without writing a stop"
        else:
            reason = f"the process ended while it was {previous}"
        row["state"] = "stopped"
        row["stop_reason"] = row.get("stop_reason") or row.get("last_error") or reason
    row["stopped_at"] = row.get("stopped_at") or row.get("updated_at")
    return row


def started_by() -> str:
    """Who started this process, in words a person reads at boot.

    launchd names the job in `XPC_SERVICE_NAME` for whatever it runs; a shell does not. The
    difference matters after an update: a job started by hand has nothing to start it again
    (ENG-105, so the seat logs which one it is).
    """
    label = (os.environ.get("XPC_SERVICE_NAME") or "").strip()
    if label and label != "0":
        return f"launchd job {label}"
    if os.environ.get("INVOCATION_ID") or os.environ.get("JOURNAL_STREAM"):
        return "systemd unit"
    return "a terminal"


def _restart_argv() -> list[str]:
    """The command that started this process, as best it can tell.

    `sys.orig_argv` is the interpreter's own command line, which Hermes' launcher needs: it
    runs the CLI as ``python -I -c <program> talvan run``, and only orig_argv still holds the
    program text (``sys.argv[0]`` is the string ``-c``). On an interpreter without it, the
    ``hermes`` launcher is the next best thing; failing both, Python is run with sys.argv,
    which is only right for a plain script.
    """
    original = getattr(sys, "orig_argv", None)
    if original:
        return [str(a) for a in original]
    argv = [str(a) for a in sys.argv]
    if not argv:
        return [sys.executable]
    first = argv[0]
    if first in ("-c", "-"):
        launcher = shutil.which("hermes")
        if launcher:
            return [launcher, *argv[1:]]
        # `-c` and `-` carry their program text in the argument, and it is not in argv: Python
        # run with either word is a syntax error, not a seat. What follows is the command.
        # (`python -m` never reaches here: it puts the module's path in argv[0].)
        return [sys.executable, *argv[1:]]
    if first.endswith(".py"):
        return [sys.executable, *argv]
    found = first if os.path.isabs(first) else (shutil.which(first) or "")
    if found and os.access(found, os.X_OK):
        return [found, *argv[1:]]
    return [sys.executable, *argv]


def reexec() -> None:
    """Start this seat again, in place, on the code that is on disk now.

    Re-exec rather than exit: the pid launchd knows does not change, nothing restarts the job
    out from under `hermes talvan status`, and every module is imported fresh. If the exec
    fails the caller exits 75 instead, which the boot agent's KeepAlive restarts (ENG-105).
    """
    argv = _restart_argv()
    log.info("re-exec: %s", " ".join(argv))
    os.execv(argv[0], argv)


# --------------------------------------------------------------------------- heartbeat

class Heartbeat(threading.Thread):
    """Renews the lease and carries stop/steer back from Talvan."""

    def __init__(self, client: Client, run: str, interval: int, status: Status):
        super().__init__(name="talvan-heartbeat", daemon=True)
        self.client = client
        self.run_id = run
        self.interval = max(1, int(interval))
        self.status = status
        self.stop_event = threading.Event()
        self.cancel_event = threading.Event()
        self._steers: list[dict] = []
        self._lock = threading.Lock()
        self.cancel_reason = ""
        self._next = time.time() + self.interval
        # What the live turn is doing: seconds gone, calls made, files touched. Set by the turn
        # runner on each stream event, carried on the next heartbeat so the page can draw it.
        self.progress: Optional[dict] = None
        # Where the run's work lives (ENG-71), read by every heartbeat so Talvan keeps the
        # branch and worktree for the next wake.
        self.workspace: Optional[dict] = None

    def set_progress(self, progress: Optional[dict]) -> None:
        self.progress = progress

    def set_workspace(self, workspace: Optional[dict]) -> None:
        self.workspace = workspace

    def run(self) -> None:
        while not self.stop_event.wait(max(0.0, self._next - time.time())):
            self._next = time.time() + self.interval
            try:
                answer = self.client.heartbeat(self.run_id, wait_seconds=0,
                                               progress=self.progress,
                                               workspace=self.workspace)
            except RunClosed as exc:
                self.cancel_reason = str(exc.message)
                self.cancel_event.set()
                return
            except Refused as exc:
                self.cancel_reason = str(exc.message)
                self.cancel_event.set()
                return
            except TalvanError as exc:
                log.warning("heartbeat failed (%s); lease may lapse: %s", exc.status, exc.message)
                continue
            self.status.heartbeat(self.run_id, self.progress)
            steers = answer.get("steers") or []
            if steers:
                with self._lock:
                    self._steers.extend(s for s in steers if isinstance(s, dict))
            if answer.get("cancel"):
                self.cancel_reason = str(answer.get("reason") or "the person stopped it")
                self.cancel_event.set()
                return

    def take_steers(self) -> list[dict]:
        with self._lock:
            out, self._steers = self._steers, []
        return out

    def add_steers(self, rows: list[dict]) -> None:
        """Steers that arrived on a step's response, for the next turn to read."""
        with self._lock:
            self._steers.extend(s for s in rows if isinstance(s, dict))

    def stop(self) -> None:
        self.stop_event.set()


# --------------------------------------------------------------------------- the seat

class Seat:
    def __init__(self, settings: Optional[Settings] = None, client: Optional[Client] = None,
                 token: Optional[str] = None):
        self.settings = settings or load_settings()
        self._token = token
        self._token_source = "argument" if token else None
        self.client = client
        self.status = Status()
        self.stop_event = threading.Event()
        # One slot per concurrent run. A slot is held from the moment a run is claimed until
        # its thread finishes; the poll loop only claims when a slot is free, so the seat never
        # takes more work than it can drive.
        self.concurrency = max(1, min(32, int(self.settings.concurrency or 4)))
        self._slots = threading.Semaphore(self.concurrency)
        self._threads: dict[str, threading.Thread] = {}
        # Re-entrant: a signal handler runs in the main thread and arms the stop under this
        # same lock, and the main thread may already hold it when the signal lands (ENG-105).
        self._threads_lock = threading.RLock()
        self._wake_tasks: dict[str, str] = {}
        # The wake's other fields a run needs: resume, workspace, reason (ENG-71).
        self._wake_meta: dict[str, dict] = {}
        self._heartbeats: set[Heartbeat] = set()
        self._heartbeats_lock = threading.Lock()
        self._lock_file = None
        self._refusal = ""
        self._stopping = False
        # Why this process is stopping (a signal, an update), in the words a run is ended with.
        self._stopping_reason = ""
        # The update this process has committed to come back on. Only the poll loop's own
        # thread execs it, and only if nothing has asked the seat to stop since (ENG-105).
        self._restart_onto: Optional[dict] = None
        # The signal that asked this process to stop, if any. A stop outranks an update, and
        # the signal handler records it under the same lock that arms the restart (ENG-105).
        self._stop_signal: Optional[int] = None
        # One monotonic deadline for the whole stop (drain + join), armed when it is asked
        # for, not when the poll happens to return (ENG-105).
        self._stop_deadline: Optional[float] = None
        self._watcher: Optional[update_mod.UpdateWatcher] = None

    # -- live runs --------------------------------------------------------
    def _register_heartbeat(self, hb: Heartbeat) -> None:
        with self._heartbeats_lock:
            self._heartbeats.add(hb)

    def _unregister_heartbeat(self, hb: Heartbeat) -> None:
        with self._heartbeats_lock:
            self._heartbeats.discard(hb)

    def cancel_workers(self) -> None:
        """Ask every live run to stop at its next safe point (turn end or heartbeat)."""
        with self._heartbeats_lock:
            live = list(self._heartbeats)
        for hb in live:
            hb.cancel_event.set()

    def open_runs(self) -> list[str]:
        """Runs a previous process left open, one id each.

        A transient failure to list them is not fatal: the poll loop retires a dead run's
        lease on its own, so the seat can keep working. A refused token is fatal and is
        raised for the caller to park on.
        """
        assert self.client is not None
        try:
            rows = self.client.open_runs()
        except Refused:
            raise
        except TalvanError as exc:
            log.warning("could not list open runs: %s", exc.message)
            return []
        out: list[str] = []
        for row in rows:
            run = str(row.get("id") or "")
            if run and run not in out:
                out.append(run)
        return out

    # -- token / client ---------------------------------------------------
    def ensure_client(self) -> Client:
        if self.client is not None:
            return self.client
        if not self._token:
            self._token, self._token_source = secrets.read_token(data_dir())
        self.status.set(api_base=self.settings.api_base, token_source=self._token_source)
        self.client = Client(self.settings.api_base, self._token)
        return self.client

    # -- single instance ---------------------------------------------------
    def acquire_lock(self, quiet: bool = False) -> bool:
        path = lock_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "a+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.seek(0)
            other = fh.read().strip()
            fh.close()
            if not quiet:
                log.info("another supervisor already holds the long-poll%s", f" (pid {other})" if other else "")
            return False
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        self._lock_file = fh
        return True

    def release_lock(self) -> None:
        if self._lock_file is not None:
            try:
                fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_UN)
                self._lock_file.close()
            except OSError:
                pass
            self._lock_file = None
        try:
            lock_path().unlink()
        except OSError:
            pass

    # -- context -----------------------------------------------------------
    def remember_task(self, run: str, task: str) -> None:
        """The wake's whole ask. The run's context only names the session's title, which is the
        first line cut to 80 characters (ENG-171); the brief is built from this instead."""
        if run and task:
            with self._threads_lock:
                self._wake_tasks[run] = task

    def remember_wake(self, run: str, wake: Optional[dict]) -> None:
        """Keep the wake's resume/workspace/reason for the run, so its lane and branch resume."""
        if run and isinstance(wake, dict):
            meta = {k: wake.get(k) for k in ("resume", "workspace", "reason") if wake.get(k) is not None}
            with self._threads_lock:
                self._wake_meta[run] = meta

    def wake_meta(self, run: str) -> dict:
        with self._threads_lock:
            return dict(self._wake_meta.get(run) or {})

    def context(self, run: str) -> dict:
        ctx = self._context(run)
        with self._threads_lock:
            task = self._wake_tasks.get(run, "")
        if task and not ctx.get("task"):
            ctx["task"] = task
        return ctx

    def _context(self, run: str) -> dict:
        ctx = self.client.context(run)  # type: ignore[union-attr]
        pending = ctx.get("pending_calls") or []
        if pending:
            log.info("run %s has %d committed call(s) never run; resuming", run, len(pending))
            out = self.client.resume(run)  # type: ignore[union-attr]
            log.info("resume: %s", json.dumps(out)[:400])
            ctx = self.client.context(run)  # type: ignore[union-attr]
        return ctx

    # -- one turn ----------------------------------------------------------
    def _cancelled(self, heartbeat: Optional["Heartbeat"]) -> bool:
        """Whether this run must stop now: the seat is stopping or Talvan cancelled the run."""
        return (self._stopping or self.stop_event.is_set()
                or (heartbeat is not None and heartbeat.cancel_event.is_set()))

    def _wait_before_gateway_retry(self, seconds: float, heartbeat: Optional["Heartbeat"],
                                   deadline: float, waiting_since: float) -> None:
        """Sleep before trying the gateway again, in slices so a stop is heard at once.

        The elapsed progress keeps moving so the session page shows the turn is still alive while
        no model call can happen.
        """
        retry_at = min(time.monotonic() + max(0.0, seconds), deadline)
        while not self._cancelled(heartbeat):
            now = time.monotonic()
            if now >= retry_at:
                return
            if heartbeat is not None:
                heartbeat.set_progress({"elapsed_seconds": int(now - waiting_since),
                                        "calls": 0, "files": 0})
            time.sleep(min(GATEWAY_WAIT_POLL, retry_at - now))

    @staticmethod
    def _gateway_retryable(exc: TurnError) -> bool:
        """Whether the gateway refused the turn before it did any work.

        Only a refusal before a session starts may be tried again: a turn that already ran a
        tool, spent tokens or wrote output has side effects and must not replay its brief.
        """
        return (exc.kind == "gateway" and not exc.calls and not exc.partial
                and not exc.usage and not exc.session_id)

    def _run_turn_when_gateway_ready(self, run: str, brief: str, turn_settings: Settings, *,
                                     step_no: int, asked: Optional[thinking.Model],
                                     heartbeat: Optional["Heartbeat"], deadline: float,
                                     step_ceiling: float, continue_name: str = "",
                                     extra_env: Optional[dict] = None) -> TurnResult:
        """Run one turn now, or wait out a restarting Hermes gateway and run it once it is back.

        While an update drains the gateway or it starts again, `hermes chat` refuses the turn
        before any session exists: no model ran, no model-order step was taken and nothing was
        spent. The seat keeps its lease with the heartbeat, shows `waiting for the gateway`, and
        tries the same turn again until the step's own deadline (ENG-294).
        """
        wait = GATEWAY_RETRY_SECONDS
        waiting_since: Optional[float] = None
        waited_gateway = False
        try:
            while True:
                if self._cancelled(heartbeat):
                    raise TurnError("the Hermes turn was cancelled", kind="cancelled",
                                    gateway_wait=waited_gateway)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    waited = " while waiting for the Hermes gateway" if waited_gateway else ""
                    raise TurnError(
                        f"the Hermes turn was stopped at its {max(1, round(step_ceiling))}s ceiling"
                        + waited,
                        kind="ceiling", gateway_wait=waited_gateway)
                if waiting_since is not None:
                    # The wait is over and the retried turn is starting: stop saying the seat is
                    # waiting before the turn's own duration counts as wait (ENG-294).
                    waited = time.monotonic() - waiting_since
                    log.info("run %s: the gateway is back after %ds; the turn ran", run,
                             int(waited))
                    record("gateway.ready", run=run, step=step_no, waited_seconds=int(waited))
                    self.status.waiting_gateway(run, False)
                    waiting_since = None
                try:
                    turn = run_turn(
                        brief, turn_settings,
                        cancel=heartbeat.cancel_event if heartbeat else None,
                        timeout=remaining,
                        progress=heartbeat.set_progress if heartbeat else None,
                        model=asked.model if asked else None,
                        provider=asked.provider if asked else None,
                        continue_name=continue_name, extra_env=extra_env)
                except TurnError as exc:
                    if exc.kind == "ceiling" and waited_gateway:
                        # The last retry was given what was left of the step ceiling and ran out
                        # of it inside the child: keep the wait in the sentence a person reads and
                        # keep the partial answer the attempt had produced (ENG-294).
                        raise TurnError(
                            f"the Hermes turn was stopped at its {max(1, round(step_ceiling))}s "
                            "ceiling while waiting for the Hermes gateway",
                            stderr=exc.stderr, code=exc.code, partial=exc.partial,
                            kind="ceiling", usage=exc.usage, session_id=exc.session_id,
                            calls=exc.calls, gateway_wait=True) from None
                    if not self._gateway_retryable(exc):
                        raise
                    if waiting_since is None:
                        waiting_since = time.monotonic()
                        waited_gateway = True
                        log.warning("run %s: the Hermes gateway is not ready (%s); waiting for it",
                                    run, exc)
                        record("gateway.waiting", run=run, step=step_no, error=str(exc)[:300])
                    self.status.waiting_gateway(run, True, str(exc))
                    self._wait_before_gateway_retry(wait, heartbeat, deadline, waiting_since)
                    wait = min(GATEWAY_RETRY_MAX, wait * 2)
                    continue
                return turn
        finally:
            if waiting_since is not None:
                self.status.waiting_gateway(run, False)

    def think(self, run: str, ctx: dict, steers: Optional[list] = None,
              results: Optional[list] = None, step_no: int = 0,
              heartbeat: Optional["Heartbeat"] = None,
              called_tools: Optional[set[str]] = None,
              cwd: Optional[str] = None, extra_env: Optional[dict] = None,
              continue_name: str = "") -> Turn:
        """One turn of work, on the model Talvan's order names for this job.

        The order is tried first to last (capped at ``thinking.MAX_MODELS``), all sharing one
        step time limit (``turn_timeout_seconds``). A model that fails (its provider ended the
        turn, or it went quiet) is left for the next one, and the step says which model was
        left and why. A turn whose answer cannot be read is asked again on the same model, up
        to three times, summing the usage across every attempt (failed models and retries) on
        the step. With no order from Talvan there is one model, the seat's own, and every
        failure ends the run as before.
        """
        models = thinking.models_of(ctx)
        order = thinking.order_of(ctx)
        title = str((ctx.get("session") or {}).get("title") or "Talvan session").strip()
        pending = list_pending()
        step_ceiling = float(self.settings.turn_timeout_seconds or DEFAULT_TIMEOUT)
        deadline = time.monotonic() + step_ceiling
        switches: list[thinking.Switch] = []
        attempts: list[dict] = []
        problem = "empty"
        last_error: Optional[TurnError] = None
        last_partial = ""
        candidates: list[Optional[thinking.Model]] = list(order) if order else [None]

        def _stop_error(exc: TurnError, asked_model: Optional[thinking.Model], *,
                        ran_model: bool) -> TurnError:
            """Keep earlier model switches, accumulated step usage and any partial work
            when the step ends on a non-model stop (ceiling, cancel, start)."""
            cur_work = ran_model and bool(exc.partial or exc.usage)
            if not switches and not attempts and (not cur_work or asked_model is None):
                return exc
            partial = exc.partial or last_partial
            prior = list(attempts)
            if ran_model and not thinking.usage_report(exc.usage, models,
                                                       asked_model if cur_work else None):
                # A model ran and was stopped (time limit, cancel, stall) before Hermes settled
                # and wrote its ledger: mark its cost unknown so earlier spend is not shown as total.
                prior.append(thinking.unknown_usage())
            report = thinking.report(
                ctx=ctx,
                ledger=exc.usage if cur_work else {},
                asked=asked_model if cur_work else None,
                switches=switches,
                to_name=(None if cur_work else ""),
                prior_usage=prior or None,
            )
            wrapped = OrderExhausted(exc, report, switches)
            if partial and not wrapped.partial:
                wrapped.partial = partial
            return wrapped

        for idx, asked in enumerate(candidates):
            has_next = idx + 1 < len(candidates)
            nudge = ""
            last_error = None
            for attempt in range(3):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    exc = TurnError(
                        f"the Hermes turn was stopped at its {max(1, round(step_ceiling))}s ceiling",
                        kind="ceiling",
                    )
                    raise _stop_error(exc, asked, ran_model=False)
                brief = prompt_mod.build_prompt(ctx, steers=steers, nudge=nudge, results=results,
                                                pending=pending,
                                                owner_label=self.settings.owner_label)
                log.debug("turn brief for %s:\n%s", run, brief[:4000])
                # Under the floor, free the leftovers first, so this turn starts instead of
                # dying with ENOSPC (ENG-287).
                self.sweep_disk(why="low disk", low_only=True)
                try:
                    turn_settings = self._turn_settings(ctx)
                    if cwd:
                        turn_settings = replace(turn_settings, cwd=str(cwd))
                    turn = self._run_turn_when_gateway_ready(
                        run, brief, turn_settings, step_no=step_no, asked=asked,
                        heartbeat=heartbeat, deadline=deadline, step_ceiling=step_ceiling,
                        continue_name=continue_name, extra_env=extra_env)
                except TurnError as exc:
                    if exc.partial:
                        last_partial = exc.partial
                    if exc.kind == "disk":
                        # The disk was full: sweep once and try the same turn again. Only
                        # one retry on the same model, so a machine that is really out of
                        # room ends the run with the plain message, never loops.
                        swept = self.sweep_disk(why="disk full")
                        if attempt == 0 and swept is not None and swept.freed_bytes > 0:
                            log.info("run %s: disk was full; freed %s and trying the turn again",
                                     run, swept.line())
                            record("disk.retry", run=run, step=step_no, freed_gb=swept.freed_gb)
                            continue
                    if exc.kind == "stalled":
                        # A thread that stops making progress is dead, not slow (ENG-128). This
                        # used to hand the run to the next model, which drove a thread that was
                        # never coming back and left the seat reading quiet while it did. Record
                        # the thread dead, end the run with a plain reason, and let the next wake
                        # open a fresh thread. One attempt per stalled thread.
                        if order and asked is not None:
                            switches.append(thinking.Switch(left=asked, reason="stalled",
                                                            minutes=exc.minutes))
                        self._thread_stalled(run, exc, asked, step_no)
                        raise _stop_error(_stalled_error(exc), asked, ran_model=True) from None
                    reason = _model_reason(exc)
                    if not reason or not order or asked is None:
                        # The seat stopped this turn, Hermes would not start, or there is no next
                        # model to move to: the run ends saying why, keeping any switches or
                        # earlier attempt usage already spent on this step. A ceiling reached
                        # while waiting for the gateway called no model, so it is booked as such,
                        # and a disk error named no model either.
                        ran_model = exc.kind not in ("start", "disk") and not exc.gateway_wait
                        raise _stop_error(exc, asked, ran_model=ran_model) from None
                    attempt_usage = (thinking.usage_report(exc.usage, models, asked)
                                     if exc.usage else {})
                    attempts.append(attempt_usage or thinking.unknown_usage())
                    switches.append(thinking.Switch(left=asked, reason=reason,
                                                    minutes=exc.minutes))
                    log.warning("run %s: %s failed (%s); %s", run, asked.name, reason,
                                "moving to the next model in the order" if has_next
                                else "no other model in the order")
                    record("model.left", run=run, step=step_no, model=asked.model,
                           provider=asked.provider, reason=reason, minutes=exc.minutes,
                           cost_usd=(exc.usage or {}).get("estimated_cost_usd"),
                           error=str(exc)[:300])
                    last_error = exc
                    break
                self.status.bump("turns")
                log.info("turn for %s: %d chars, %d ms, session %s%s", run, len(turn.text),
                         turn.duration_ms, turn.session_id or "?",
                         f", on {asked.name}" if asked else "")
                record("turn.finished", run=run, step=step_no, session=turn.session_id,
                       chars=len(turn.text), duration_ms=turn.duration_ms, events=turn.events,
                       model=turn.usage.get("model") or turn.asked_model,
                       cost_usd=turn.usage.get("estimated_cost_usd"))
                # The turn is a real Hermes session; name it so it reads as part of one Talvan thread
                # in the owner's session list instead of an untitled one-off.
                if turn.session_id:
                    self.status.attach(turn.session_id, run=run)
                    rename_session(turn.session_id, f"Talvan · {title} · step {step_no}")
                try:
                    answer = prompt_mod.parse_answer(turn.text)
                except prompt_mod.AnswerError as exc:
                    problem = "block"
                    attempt_usage = (thinking.usage_report(turn.usage, models, asked, turn.duration_ms)
                                     if turn.usage else {})
                    attempts.append(attempt_usage or thinking.unknown_usage(turn.duration_ms))
                    log.warning("the turn's Talvan block was unusable (%s); asking once more", exc)
                    record("turn.unreadable_block", run=run, step=step_no, error=str(exc))
                    nudge = (f"Your Talvan block could not be read: {exc}. If you still need Talvan to "
                             "act, end with exactly one ```talvan fenced block holding "
                             '{"calls": [...]} and nothing after it. If you do not, answer normally '
                             "with no block.")
                    continue
                # Check the calls the way Talvan will (ENG-77's note shape, the one-line why), and
                # ask once more before posting rather than spend a step on a refusal. The last
                # attempt posts whatever it has: Talvan is the authority, not this check.
                problems = notes.preflight(answer.calls, ctx.get("tools") or [])
                if problems and attempt < 2:
                    attempt_usage = (thinking.usage_report(turn.usage, models, asked, turn.duration_ms)
                                     if turn.usage else {})
                    attempts.append(attempt_usage or thinking.unknown_usage(turn.duration_ms))
                    problem = "preflight"
                    log.info("run %s: %d call problem(s) Talvan would refuse; asking again before "
                             "posting", run, len(problems))
                    record("turn.preflight", run=run, step=step_no, problems=len(problems),
                           first=problems[0][:300])
                    nudge = prompt_mod.preflight_nudge(turn.text, problems)
                    continue
                if answer.text.strip() or answer.calls:
                    # A turn with no Talvan block while the brief (review job or brief file) still
                    # expected Talvan calls is a lost turn, never a finished answer (ENG-109). The
                    # block is what counts, not how many shell or file tools the turn used before
                    # it lost the model: half a brief is not an answer either way.
                    if not answer.calls:
                        missing = prompt_mod.expected_calls(ctx, called_tools)
                        if missing:
                            exc = TurnError(
                                "the turn made no Talvan calls, so the rest of the brief did not run",
                                stderr=turn.stderr,
                                code=turn.exit_code,
                                partial="",
                                kind="failed",
                                usage=turn.usage,
                            )
                            # Tool names belong in the record, never in the sentence the issue reads.
                            record("turn.missing_calls", run=run, step=step_no, expected=missing,
                                   called=sorted(called_tools))
                            if not order or asked is None:
                                raise _stop_error(exc, asked, ran_model=True) from None
                            attempt_usage = (thinking.usage_report(turn.usage, models, asked, turn.duration_ms)
                                             if turn.usage else {})
                            attempts.append(attempt_usage or thinking.unknown_usage(turn.duration_ms))
                            switches.append(thinking.Switch(left=asked, reason="error"))
                            log.warning("run %s: %s made no calls while the brief expected %s; %s",
                                        run, asked.name, ", ".join(missing[:4]),
                                        "moving to the next model in the order" if has_next
                                        else "no other model in the order")
                            record("model.left", run=run, step=step_no, model=asked.model,
                                   provider=asked.provider, reason="error",
                                   error=str(exc)[:300])
                            last_error = exc
                            break
                    prior = list(attempts)
                    if not thinking.usage_report(turn.usage, models, asked, turn.duration_ms):
                        prior.append(thinking.unknown_usage())
                    return Turn(answer, thinking.report(
                        ctx=ctx, ledger=turn.usage, asked=asked,
                        latency_ms=turn.duration_ms, switches=switches,
                        prior_usage=prior or None))
                # A turn that ends with an empty message posts an empty step, and Talvan shows the
                # person "The model gave no answer" with the run failed: the seat looks broken and
                # nobody learns why. The commonest cause is a restart that killed the turn in flight
                # (the gateway is its own process), so one more turn usually recovers the work.
                problem = "empty"
                attempt_usage = (thinking.usage_report(turn.usage, models, asked, turn.duration_ms)
                                 if turn.usage else {})
                attempts.append(attempt_usage or thinking.unknown_usage(turn.duration_ms))
                log.warning("turn for %s ended with no answer (%d chars, %d events, %.0fs, exit %s%s); "
                            "asking once more", run, len(turn.text), turn.events,
                            turn.duration_ms / 1000.0, turn.exit_code,
                            f", {turn.error}" if turn.error else "")
                record("turn.empty", run=run, step=step_no, duration_ms=turn.duration_ms,
                       events=turn.events, exit_code=turn.exit_code, error=turn.error)
                nudge = ("Your previous turn ended with an empty message: you said nothing and asked "
                         "Talvan for nothing. Say now, in plain prose, what you did and where the work "
                         "stands. If Talvan has to act, end with the one fenced ```talvan block.")
            else:
                # Three turns on this model and nothing a person could read: with an order to try,
                # the next model may still answer, so say why this one was left and move on.
                if not order or asked is None:
                    continue
                switches.append(thinking.Switch(left=asked, reason="error"))
                log.warning("run %s: %s gave no usable answer three times; %s", run, asked.name,
                            "moving to the next model in the order" if has_next
                            else "no other model in the order")
                record("model.left", run=run, step=step_no, model=asked.model,
                       provider=asked.provider, reason="error", problem=problem)
        if last_error is not None:
            report = thinking.report(
                ctx=ctx, ledger={}, asked=None, switches=switches,
                to_name="", prior_usage=attempts or None)
            wrapped = OrderExhausted(last_error, report, switches)
            if last_partial and not wrapped.partial:
                wrapped.partial = last_partial
            raise wrapped
        log.error("run %s: no answer after 3 turns (last problem: %s); posting the reason",
                  run, problem)
        record("turn.gave_up", run=run, step=step_no, problem=problem)
        return Turn(prompt_mod.Answer(
            text=(EMPTY_ANSWER_TEXT if problem == "empty" else UNREADABLE_BLOCK_TEXT), calls=[]),
            thinking.report(ctx=ctx, ledger={}, asked=None, switches=switches,
                            to_name="" if switches else None, prior_usage=attempts or None))

    def _thread_stalled(self, run: str, exc: TurnError, asked: Optional[thinking.Model],
                        step_no: int) -> dict:
        """The thread a stalled turn was on is dead: record it and stop being attached to it.

        Its id, the time and the reason sit in the status file beside the run, so the seat's own
        line and Talvan read the same record, and ``Status.attach`` refuses the id if anything
        ever offers it again.
        """
        thread = str(exc.session_id or "")
        entry = self.status.mark_dead(thread, run=run, reason="stalled", minutes=exc.minutes,
                                      model=(asked.model if asked else ""), detail=str(exc))
        record("thread.dead", run=run, step=step_no, thread=thread, reason="stalled",
               minutes=exc.minutes, model=(asked.model if asked else ""), error=str(exc)[:300])
        log.error("run %s step %d: thread %s stalled (%s); marked dead, the run ends, the next "
                  "wake opens a fresh thread", run, step_no, thread or "?",
                  _minutes_word(exc.minutes))
        return entry

    def _turn_settings(self, ctx: dict) -> Settings:
        """The settings one turn runs with.

        A turn somebody else asked for gets `guest_toolsets` when the owner set one, so a colleague
        cannot reach the terminal even if the brief is ignored. Empty means the seat's own toolsets:
        the gate and the brief are then the only guard, which is stated plainly in the docs rather
        than pretended away.
        """
        if not self.settings.personal_agent or owner_match(self.settings, ctx) in ("id", "name"):
            return self.settings
        guest = str(getattr(self.settings, "guest_toolsets", "") or "").strip()
        if not guest:
            return self.settings
        from dataclasses import replace
        return replace(self.settings, toolsets=guest)

    # -- what may leave ----------------------------------------------------
    def grants(self) -> dict:
        """The owner's standing grants, read fresh each time so editing the file needs no restart."""
        path = self.settings.grants_path or str(data_dir() / "grants.json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh) or {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("grants file %s unreadable (%s); treating as no grants", path, exc)
            return {}

    def _save_draft(self, run: str, step_no: int, ctx: dict, verdict: dict, text: str,
                    drew: list[str]) -> str:
        """The reply the owner did not release, on disk, one file per draft, newest first in the log."""
        folder = data_dir() / "drafts"
        folder.mkdir(parents=True, exist_ok=True)
        session = ctx.get("session") or {}
        asker = ctx.get("asker") or {}
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        path = folder / f"{stamp}-{run[-6:]}-step{step_no}.md"
        head = {
            "run": run, "step": step_no, "session": session.get("id"),
            "session_title": session.get("title"), "product": session.get("product"),
            "asker": {"id": asker.get("id"), "name": asker.get("name")},
            "outcome": verdict.get("outcome"), "reason": verdict.get("reason"),
            "drew_on": drew, "held": verdict.get("held"),
        }
        body = ("<!-- draft\n" + json.dumps(head, indent=2, ensure_ascii=False) + "\n-->\n\n"
                + text.strip() + "\n")
        path.write_text(body, encoding="utf-8")
        record("release.held", run=run, step=step_no, draft=str(path),
               outcome=verdict.get("outcome"), held=verdict.get("held"),
               asker_id=asker.get("id"), asker_name=asker.get("name"))
        return str(path)

    def gate_release(self, run: str, ctx: dict, session: dict,
                     answer: "prompt_mod.Answer", step_no: int) -> "prompt_mod.Answer":
        """Decide whether this reply may be posted to the person who asked.

        The owner, an ordinary seat and a seat with no relation on the wake all pass straight
        through: this only ever narrows what a personal seat says to somebody else, and the
        default, in draft mode, is to hold.
        """
        if not self.settings.personal_agent:
            return answer
        if owner_match(self.settings, ctx) in ("id", "name", "off"):
            return answer
        asker = ctx.get("asker") or {}
        drew, text = release_mod.parse_drew_on(answer.text)
        verdict = release_mod.release(
            drew,
            session.get("scope") or [],
            grants=release_mod.grants_for_asker(self.grants(), str(asker.get("id") or ""),
                                                str(asker.get("name") or "")),
            kind=str((ctx.get("intent") or {}).get("kind") or ""),
            ceiling=session.get("ceiling") or [],
        )
        record("release.decided", run=run, step=step_no, outcome=verdict.get("outcome"),
               reason=verdict.get("reason"), drew_on=drew, held=verdict.get("held"),
               relation=session.get("asker_relation"))
        if verdict["outcome"] == "send":
            return prompt_mod.Answer(text=text, calls=answer.calls)
        if verdict["outcome"] == "summarise":
            # The brief already asked for summary-only; keep the body and drop any call that
            # would act on behalf of somebody with no standing to ask for it.
            return prompt_mod.Answer(text=text, calls=answer.calls)
        where = self._save_draft(run, step_no, ctx, verdict, text, drew)
        log.info("run %s step %d: holding a reply to %s (%s); draft %s", run, step_no,
                 asker.get("name") or asker.get("id") or "a colleague", verdict["reason"], where)
        return prompt_mod.Answer(
            text=release_mod.deflect_text(
                verdict["outcome"], release_mod.deflect_line(self.settings.owner_label)) or text,
            calls=[])

    # -- one run -----------------------------------------------------------
    def _fail_turn(self, run: str, exc: TurnError, session: dict,
                   report: Optional[thinking.StepReport] = None,
                   ctx: Optional[dict] = None) -> bool:
        """A turn that could not finish: post what it produced, then say why it stopped.

        The answer, the reasoning and the list of changes are the expensive part; the issue's
        failure was that a stopped turn threw all of it away. A partial answer — or a failed turn
        that already spent tokens or switched models — goes as the next step with
        ``outcome="failed"``, and ``/end {error}`` fails the session if the step did not already
        close it. What the turn cost and which models were left go on that same step: the models
        ran and were paid for, so the month's spend counts them. Model/provider failures also carry
        ``model_error`` so Talvan never closes the run as answered and tells the issue (ENG-109).
        """
        if report is None and exc.usage:
            report = thinking.StepReport(
                usage=thinking.usage_report(exc.usage, thinking.models_of(ctx)))
        text = (exc.partial or "").strip()
        has_spend = bool(report and report.usage and (
            report.usage.get("cost_usd") or report.usage.get("input_tokens")
            or report.usage.get("output_tokens")
        ))
        has_report = bool(report and (report.route or has_spend))
        model_err = _model_error(exc)
        record("turn.failed", run=run, failure_kind=exc.kind, error=str(exc)[:300])
        # A turn killed by a full disk never ran, so there is no partial work: post the plain
        # words as a failed step anyway, so the person reads why on the issue, not just a
        # failed run with nothing on it (ENG-287).
        if text or has_report or exc.kind == "disk":
            step_no = int(session.get("steps") or 0) + 1
            if text:
                # The text is a message, so a text-only step ends the session. Say in that same
                # step why it stopped, or the person reads half an answer as a finished one.
                body = (f"{text}\n\n**Stopped before finishing:** {exc}. Above is the work it had "
                        "done; ask again to continue.")
            elif exc.kind == "disk":
                body = str(exc)
            else:
                body = f"No model finished this turn. {exc}"
            try:
                out = self.client.step(  # type: ignore[union-attr]
                    run, step_no, body, [],
                    usage=(report.usage or None) if report else None,
                    route=(report.route or None) if report else None,
                    note=(report.note or None) if report else None,
                    outcome="failed",
                    model_error=model_err)
                self.status.bump("steps")
                self.status.update_run(run, last_step_at=now_iso(),
                                       session_state=out.get("state") or "failed")
                if out.get("done"):
                    self.status.update_run(run, last_error=str(exc))
            except TalvanError as stop:
                log.warning("run %s: could not post the stopped turn's work: %s", run, stop.message)
        # The run is given back even when the step above closed it: the ending still carries the
        # reason and model_error, so nothing reads the trace as answered.
        self.status.update_run(run, last_error=str(exc))
        try:
            self.client.end(run, error=str(exc), model_error=model_err)  # type: ignore[union-attr]
            return True
        except RunClosed:
            # Someone else's ending already closed it; the failure is on the trace.
            return True
        except TalvanError as stop:
            log.debug("end %s with an error: %s", run, stop.message)
            return False

    def _claim_lane(self, run: str, ctx: dict, session: dict,
                    github: Optional[dict], gh: dict, meta: dict, hb) -> tuple:
        """Claim a lane that resets and cut its branch (ENG-312).

        A lane that will not reset is named with the file that blocked it and left alone; the
        next free lane is tried. When none is left, returns lane None and the caller puts the
        wake back with the reason. Returns (lane, ws, extra_env, lane_cwd, cancelled, failures).

        A token shadowed by the profile's .env (ENG-228), a failed rescue push (ENG-117) or a
        full disk (ENG-287) ends the run instead of trying another lane: the lane is released
        and the exception is re-raised for drive() to tell the person.
        """
        failures: list[dict] = []
        try:
            pool = workspace_mod.LanePool(self.settings.lanes_dir)
        except workspace_mod.WorkspaceError as exc:
            log.warning("run %s: no lane: %s", run, exc)
            record("workspace.failed", run=run, error=str(exc)[:300])
            return None, None, None, None, False, [{"lane": "", "blocker": "",
                                                     "error": str(exc)[:300]}]
        skipped: set[str] = set()
        while True:
            lane = pool.acquire(cancel=hb.cancel_event, skip=skipped)
            if lane is None:
                break
            try:
                # Before any git call: a token the profile's .env would replace must stop
                # the run here, not inside the turn as a pull request opened as the person.
                workspace_mod.guard_run_token(gh)
                ws = workspace_mod.prepare(
                    lane.path, gh, resume=bool(meta.get("resume")),
                    prev_workspace=meta.get("workspace") or {}, run=run,
                    task=str(ctx.get("task") or ""),
                    title=str(session.get("title") or ""), settings=self.settings)
                if not github:
                    ws = {**ws, "no_github": True}
                lane_cwd = str(lane.path)
                extra_env = workspace_mod.turn_env(gh, ws, lane.path)
                hb.set_workspace(ws)
                record("workspace.ready", run=run, branch=ws.get("branch"),
                       lane=lane.name, host=ws.get("host"), token=bool(github))
                if not github:
                    log.warning(
                        "run %s: no GitHub token in the run context; using lane %s on "
                        "branch %s with this machine's own credentials", run, lane.name,
                        ws.get("branch"))
                    record("workspace.no_github", run=run, branch=ws.get("branch"),
                           next="Talvan: link the repo to the issue's team, press "
                                "Protect main, and give the app Contents: write and "
                                "Administration: write")
                return lane, ws, extra_env, lane_cwd, False, failures
            except (workspace_mod.RescueError, workspace_mod.TokenShadowed):
                # The run must stop, not move to another lane: leave this lane free for the
                # next run and let drive() end the run with the reason (ENG-117, ENG-228).
                lane.release()
                raise
            except workspace_mod.WorkspaceError as exc:
                lane.release()
                if disk.looks_full(str(exc)) or disk.cramped():
                    # A full disk breaks every lane's git writes: stop here and let drive()
                    # tell the person in plain words (ENG-287).
                    raise
                blocker = str(getattr(exc, "blocker", "") or "")
                log.warning("run %s: lane %s would not reset%s: %s", run, lane.name,
                            f" (blocked by {blocker})" if blocker else "", exc)
                record("workspace.failed", run=run, lane=lane.name, blocker=blocker,
                       error=str(exc)[:300])
                failures.append({"lane": lane.name, "blocker": blocker,
                                 "error": str(exc)[:300]})
                skipped.add(lane.name)
        return None, None, None, None, hb.cancel_event.is_set(), failures

    def _rescue_step(self, run: str, ctx: dict, session: dict, rescue: dict,
                     branch: str) -> Optional[dict]:
        """Say on the issue, in one step of this run, what a resume had to save (ENG-117).

        The step carries one ``tracker_comment_issue`` call that Talvan runs for the run; no
        model turn is spent. Returns the step's answer, or None when the session names no issue.
        """
        issue = workspace_mod.issue_identifier(str(ctx.get("task") or ""),
                                               str(session.get("title") or ""))
        call = workspace_mod.rescue_note(rescue, issue, branch)
        if not call:
            return None
        step_no = int(session.get("steps") or 0) + 1
        out = self.client.step(run, step_no, "", [call])  # type: ignore[union-attr]
        self.status.bump("steps")
        self.status.update_run(run, last_step_at=now_iso(),
                               session_state=out.get("state") or "working")
        record("workspace.rescued", run=run, step=step_no, commits=rescue.get("commits"),
               branch=rescue.get("branch"), failed=bool(rescue.get("failed")),
               results=_slim_results(out.get("results")))
        return out

    def _refuse(self, run: str, ctx: dict, session: dict, refusal: dict) -> None:
        """A wake from someone who is not the owner: nothing runs, and nobody is left guessing.

        The ask is queued on disk for the owner, a local notification says so, and the session gets
        one honest line. No turn happens, so no file, memory or shell on this machine is touched.
        """
        asker = ctx.get("asker") or {}
        row = {
            "run": run,
            "session": session.get("id"),
            "task": str(session.get("title") or "")[:400],
            "asker_id": refusal.get("asker_id") or asker.get("id"),
            "asker_name": refusal.get("asker_name") or asker.get("name"),
            "reason": refusal.get("reason"),
            "product": session.get("product"),
            "origin": session.get("origin"),
            "at": now_iso(),
        }
        path = write_pending(run, row)
        record("run.refused", **row)
        log.warning("run %s refused (%s; asker %s); queued for the owner at %s", run,
                    refusal.get("reason"), row.get("asker_name") or row.get("asker_id") or "?", path)
        notify_owner("Talvan seat: an ask needs your approval",
                     f"{row.get('asker_name') or 'Someone'} asked: {row['task'][:120]}")
        text = ("I am a personal agent, so I only act on asks from the person I belong to. Nothing "
                "has been done. This ask has been passed to them to approve.")
        try:
            step_no = int(session.get("steps") or 0) + 1
            out = self.client.step(run, step_no, text, [])  # type: ignore[union-attr]
            self.status.update_run(run, last_step_at=now_iso(),
                                   session_state=out.get("state") or "working")
        except TalvanError as exc:
            log.warning("run %s: could not post the refusal: %s", run, exc.message)
        self.status.update_run(run, last_error=f"refused: {refusal.get('reason')}")

    # -- disk --------------------------------------------------------------
    def sweep_disk(self, *, why: str, low_only: bool = False) -> Optional[disk.Sweep]:
        """Free what older runs left behind on this machine (ENG-287): leftover throwaway
        Hermes homes and idle lane build caches. Never touches a live run's files.

        With ``low_only`` nothing happens while the disk is above ``DISK_LOW_GB``: the seat
        checks before a turn, not on every wake, so a healthy machine pays nothing.
        """
        if low_only:
            free = disk.temp_free_gb()
            if free is not None and free >= disk.DISK_LOW_GB:
                return None
            # Under the floor a sweep runs at most once every ten minutes: checking before
            # every single turn would walk the lane caches for no reason.
            now = time.monotonic()
            if now - getattr(self, "_disk_swept_at", 0.0) < 600.0:
                return None
            self._disk_swept_at = now
        try:
            result = disk.sweep()
        except Exception as exc:  # noqa: BLE001 - freeing disk is never worth failing a run for
            log.debug("disk sweep skipped: %s", exc)
            return None
        if result.paths:
            log.info("disk sweep (%s): %s", why, result.line())
            record("disk.swept", why=why, freed_gb=result.freed_gb, paths=len(result.paths),
                   freed=result.paths[:20])
        return result

    def drive(self, run: str) -> None:
        assert self.client is not None
        hb = Heartbeat(self.client, run, self.settings.heartbeat_seconds, self.status)
        self._register_heartbeat(hb)
        hb.start()
        results: Optional[list] = None
        called_tools: set[str] = set()
        session_state = ""
        steps = 0
        # Whether this run is being given back on purpose and finished. A run that is not, when
        # the seat is going down, is ended with a reason rather than closed as if it answered
        # (ENG-105). See the finally below.
        finished = False
        # Whether a step of this run landed. A stop lets the turn in flight finish, so the
        # sentence the run is ended with must say what actually happened (ENG-105).
        posted = False
        ended_early = False
        lost_error: Optional[TurnError] = None
        # The line a run was refused with before its turn (a shadowed GitHub token): kept for
        # the finally so the ending carries the reason and is retried with it, never closed as a
        # plain answer (ENG-228).
        refused_error: Optional[str] = None
        # The coding seat's workspace for this run (ENG-71, ENG-84): a lane, its branch and
        # the run's GitHub token. None when the run has no repository or no lanes are set.
        ws: Optional[dict] = None
        lane = None
        extra_env: Optional[dict] = None
        lane_cwd: Optional[str] = None
        continue_name = ""
        meta: dict = {}
        try:
            ctx = self.context(run)
            session = ctx.get("session") or {}
            agent = ctx.get("agent") or {}
            asker = ctx.get("asker") or {}
            self.status.begin_run(run, session=session.get("id"), task=session.get("title"),
                                  agent=agent.get("name"))
            record("run.claimed", run=run, session=session.get("id"), task=session.get("title"),
                   asker_id=asker.get("id"), asker_name=asker.get("name"),
                   verified=owner_match(self.settings, ctx))
            refusal = (None if guest_draft_allowed(self.settings, ctx)
                       else owner_refusal(self.settings, ctx))
            if refusal:
                self._refuse(run, ctx, session, refusal)
                finished = True
                return
            if owner_match(self.settings, ctx) == "name":
                log.warning("run %s: the asker was matched by display name; set owner_id to "
                            "this asker's id (%s) for a hard gate", run, asker.get("id") or "?")
            # The coding seat: claim a lane, cut a branch and hand the turn the run's GitHub
            # token. A Tracker-issue run whose context has no `github` (the issue's repo is not
            # linked, or GitHub refused a token because main is not protected / the app lacks
            # permissions) still gets a lane and its own branch under the seat's prefix, so it
            # works in isolation and falls back to this machine's own git credentials.
            meta = self.wake_meta(run)
            github = ctx.get("github") if isinstance(ctx.get("github"), dict) else None
            origin = session.get("origin") if isinstance(session.get("origin"), dict) else {}
            on_issue = origin.get("kind") == "tracker_issue"
            if self.settings.lanes_dir and (github or on_issue):
                gh = github or {
                    "branch_prefix": workspace_mod.seat_prefix(str(agent.get("handle") or ""))
                }
                try:
                    lane, ws, extra_env, lane_cwd, cancelled, lane_failures = self._claim_lane(
                        run, ctx, session, github, gh, meta, hb)
                except workspace_mod.RescueError as exc:
                    # Local commits live only on this machine and could not be saved: stop,
                    # leave the lane as it is, and say so on the issue (ENG-117).
                    log.warning("run %s: could not save local commits: %s", run, exc)
                    record("workspace.rescue_failed", run=run, commits=exc.commits,
                           branch=exc.branch, target=exc.target, error=str(exc)[:300])
                    if on_issue:
                        try:
                            out = self._rescue_step(
                                run, ctx, session,
                                {"commits": exc.commits, "branch": exc.target,
                                 "failed": True, "error": str(exc)},
                                exc.branch)
                            if out is not None:
                                posted = True
                        except TalvanError as note_err:
                            log.warning("run %s: could not note the unsaved commits: %s",
                                        run, note_err.message)
                    try:
                        self.client.end(run, error=str(exc)[:400])  # type: ignore[union-attr]
                    except TalvanError as stop:
                        log.warning("run %s: end after the failed rescue: %s",
                                    run, stop.message)
                    session_state = "failed"
                    ended_early = True
                    return
                except workspace_mod.TokenShadowed as exc:
                    # Not a lane to run without: with no lane the turn would fall back to this
                    # machine's own credentials, which is the shadow itself. End the run with
                    # the line to delete, and leave the lane free for the next one.
                    log.error("run %s: %s", run, exc)
                    record("workspace.token_shadowed", run=run, error=str(exc)[:300])
                    self.status.update_run(run, last_error=f"token shadowed: {exc}"[:300])
                    try:
                        self.client.end(run, error=str(exc))  # type: ignore[union-attr]
                        ended_early = True
                    except TalvanError as end_exc:
                        # Try once more in the finally with the same reason: a plain end
                        # there would read to the person as answered (ENG-228).
                        log.warning("run %s: could not end it as refused (%s)", run, end_exc.message)
                        refused_error = str(exc)
                    return
                except workspace_mod.WorkspaceError as exc:
                    # A plain reset failure is handled inside _claim_lane, which names the
                    # blocking file and tries the next lane (ENG-312). Only a full disk ends
                    # the run here before any turn (ENG-287).
                    log.warning("run %s: workspace not ready: %s", run, exc)
                    record("workspace.failed", run=run, error=str(exc)[:300])
                    err = TurnError(disk.disk_error_text(), kind="disk")
                    log.error("run %s: %s", run, err)
                    ended_early = self._fail_turn(run, err, session, ctx=ctx)
                    lost_error = err
                    session_state = "failed"
                    return
                if cancelled:
                    log.info("run %s: cancelled while waiting for a lane", run)
                    return
                if lane is None:
                    # No lane would reset: never start a turn with no lane (ENG-312). The run
                    # ends through the same failed path a stopped turn takes, so the seat's
                    # status records the reason and a failed ending is given back the same way.
                    # No step is posted: no turn ran, and Talvan's ending carries the reason.
                    reason = workspace_mod.no_lane_reason(lane_failures)
                    log.warning("run %s: %s", run, reason)
                    record("workspace.no_lane", run=run, reason=reason,
                           failures=lane_failures)
                    lane_error = TurnError(reason, kind="no_lane")
                    ended_early = self._fail_turn(run, lane_error, session)
                    # If that ending did not land, the finally retries it with the same reason
                    # rather than closing the run as answered (ENG-109).
                    lost_error = lane_error
                    session_state = "failed"
                    return
                ctx = {**ctx, "talvan_workspace": ws, "wake": meta}
                rescue = ws.get("rescue") or {}
                if rescue and on_issue:
                    try:
                        out = self._rescue_step(run, ctx, session, rescue,
                                                str(ws.get("branch") or ""))
                        if out is not None:
                            session = {**session,
                                       "steps": int(session.get("steps") or 0) + 1}
                            steps = max(steps, 1)
                            posted = True
                    except TalvanError as exc:
                        log.warning("run %s: could not note the rescue on the issue: %s",
                                    run, exc.message)
            if self.settings.thread_continue and session.get("id"):
                continue_name = f"talvan-{session['id']}"
            while not self.stop_event.is_set() and not hb.cancel_event.is_set():
                if steps >= self.settings.max_steps_per_wake:
                    log.warning("run %s asked for %d steps in one wake; leaving the rest", run, steps)
                    break
                try:
                    turn = self.think(run, ctx, steers=hb.take_steers(), results=results,
                                      step_no=steps, heartbeat=hb, called_tools=called_tools,
                                      cwd=lane_cwd, extra_env=extra_env,
                                      continue_name=continue_name)
                except TurnError as exc:
                    if hb.cancel_event.is_set() or exc.kind == "cancelled":
                        log.info("run %s: the turn was stopped (%s)", run,
                                 hb.cancel_reason or "the seat is stopping")
                        return
                    log.error("run %s: %s", run, exc)
                    ended_early = self._fail_turn(run, exc, session,
                                                  report=getattr(exc, "report", None), ctx=ctx)
                    # If the failed ending did not land, the run is retried with the same reason
                    # below, never closed as a plain end (which would read as answered).
                    lost_error = exc
                    session_state = "failed"
                    return
                answer = turn.answer
                step_no = int(session.get("steps") or 0) + 1
                answer = self.gate_release(run, ctx, session, answer, step_no)
                log.info("posting step %d for %s (%d call(s))", step_no, run, len(answer.calls))
                answer_out = self.client.step(run, step_no, answer.text, answer.calls,
                                              usage=turn.report.usage or None,
                                              route=turn.report.route or None,
                                              note=turn.report.note or None)
                posted = True
                for call in answer.calls:
                    name = str(call.get("name") or "").strip()
                    if name:
                        called_tools.add(name)
                record("step.posted", run=run, step=step_no, chars=len(answer.text),
                       model=turn.report.usage.get("model"),
                       cost_usd=turn.report.usage.get("cost_usd"),
                       route=turn.report.route or None,
                       calls=[{"name": c.get("name"), "why": c.get("why")} for c in answer.calls])
                record("step.answered", run=run, step=step_no, state=answer_out.get("state"),
                       done=answer_out.get("done"), left=answer_out.get("left"),
                       results=_slim_results(answer_out.get("results")),
                       changes=answer_out.get("changes"), steers=answer_out.get("steers"))
                if ws is not None and not ws.get("pr_url"):
                    found = workspace_mod.find_pr_url(answer.text)
                    if found:
                        ws = {**ws, "pr_url": found}
                        hb.set_workspace(ws)
                        record("workspace.pr", run=run, pr_url=found)
                session_state = str(answer_out.get("state") or "working")
                self.status.bump("steps")
                self.status.update_run(run, last_step_at=now_iso(), session_state=session_state)
                results = answer_out.get("results") or None
                extra = answer_out.get("steers") or []
                if extra:
                    hb.add_steers(extra)
                if answer_out.get("state") == "stopped":
                    log.info("run %s stopped: %s", run, answer_out.get("reason"))
                if answer_out.get("done"):
                    log.info("run %s done (%s)", run, answer_out.get("state"))
                    finished = True
                    return
                if not answer.calls:
                    # A turn with no calls ends the session; if Talvan still says not done,
                    # stop rather than spin. The next wake will pick it up.
                    log.warning("run %s: no calls and not done (%s); giving the run back",
                                run, answer_out.get("state"))
                    finished = True
                    return
                steps += 1
                ctx = self.context(run)
                if ws is not None or meta:
                    ctx = {**ctx, "talvan_workspace": ws, "wake": meta}
                session = ctx.get("session") or session
        finally:
            hb.stop()
            self._unregister_heartbeat(hb)
            if hb.cancel_reason:
                log.info("run %s ended early: %s", run, hb.cancel_reason)
            record("run.ended", run=run, steps=steps, session_state=session_state,
                   cancelled=hb.cancel_reason, finished=finished)
            self.status.end_run(run)
            if not ended_early:
                if refused_error is not None:
                    # The refusal's ending did not land: one more try with the same reason, and
                    # if that fails too leave the run open so Talvan can fail it, never a plain
                    # end that would read as answered (ENG-228).
                    try:
                        self.client.end(run, error=refused_error, workspace=ws)  # type: ignore[union-attr]
                    except TalvanError as exc:
                        log.warning("run %s: could not record the refusal (%s); leaving the run "
                                    "open rather than closing it as answered", run, exc.message)
                elif lost_error is not None:
                    # A model failure that has not been recorded yet: one more try with the same
                    # reason and model_error, and if that fails too, leave the run open so Talvan
                    # can fail it. A plain end here would read as answered (ENG-109).
                    try:
                        self.client.end(run, error=str(lost_error),
                                        model_error=_model_error(lost_error),
                                        workspace=ws)  # type: ignore[union-attr]
                    except TalvanError as exc:
                        log.warning("run %s: could not record the failed ending (%s); leaving the "
                                    "run open rather than closing it as answered", run, exc.message)
                elif finished or not self._stopping_reason:
                    try:
                        self.client.end(run, workspace=ws)
                    except TalvanError as exc:
                        log.debug("end %s: %s", run, exc.message)
                else:
                    # The seat is going down with this run still open (ENG-105): give it back
                    # with a plain reason, saying what landed, never as if it answered.
                    self._end_stopped(run, self._stopping_reason, posted=posted, workspace=ws)
            if lane is not None:
                lane.release()

    # -- one run per thread ------------------------------------------------
    def _spawn(self, run: str) -> bool:
        """Start a thread for *run*; the caller holds a slot and the thread releases it.

        The start is the second half of the decision that claims an update, so it is taken
        under the same lock: a stop (an update, or a signal) armed after the poll loop
        looked must not have a wake driven into it. When a stop is armed the run is put back
        at once with a plain reason, the slot goes with it, and False says so (ENG-105).
        """
        thread = threading.Thread(target=self._drive_guarded, args=(run,),
                                  name=f"talvan-run-{run[-8:]}", daemon=True)
        with self._threads_lock:
            stopped = self._stopping or self.stop_event.is_set()
            if not stopped:
                # Register and start under the lock: a claim that looks between the two
                # would see no thread and exec over a run that is about to begin.
                self._threads[run] = thread
                thread.start()
        if stopped:
            log.info("run %s arrived while the seat is stopping; putting it back", run)
            self._slots.release()
            self._put_back(run)
            return False
        return True

    def _join_all(self, timeout: Optional[float] = None) -> None:
        """Join every run thread against one deadline, not one timeout each.

        Four runs joined for five seconds apiece would spend twenty, and launchd kills the
        job at ExitTimeOut before the stop is written and the restart runs (ENG-105).
        """
        with self._threads_lock:
            threads = list(self._threads.values())
        if timeout is None:
            for thread in threads:
                thread.join()
            return
        deadline = time.monotonic() + max(0.0, float(timeout))
        for thread in threads:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            thread.join(left)

    def _drive_guarded(self, run: str) -> None:
        """One thread's whole life: drive a run, survive its failure, give the slot back."""
        try:
            self.drive(run)
        except RunClosed as exc:
            log.info("run %s was closed under us: %s", run, exc.message)
        except Refused as exc:
            self.refuse(exc)
        except (TurnError, TalvanError) as exc:
            log.error("run %s failed: %s", run, exc)
            if getattr(exc, "stderr", ""):
                log.error("turn stderr:\n%s", exc.stderr)  # type: ignore[attr-defined]
            self._end_with_error(run, exc)
        except Exception:  # noqa: BLE001 - one bad run must not stop the other slots
            log.exception("run %s failed unexpectedly", run)
            self._end_with_error(run, None)
        finally:
            with self._threads_lock:
                self._threads.pop(run, None)
                self._wake_tasks.pop(run, None)
            self._slots.release()

    def _end_with_error(self, run: str, exc: Optional[BaseException]) -> None:
        try:
            if isinstance(exc, TurnError):
                self.client.end(run, error=str(exc),
                                model_error=_model_error(exc))  # type: ignore[union-attr]
            else:
                self.client.end(run)  # type: ignore[union-attr]
        except TalvanError:
            pass

    def _end_stopped(self, run: str, why: str, posted: bool = False,
                     workspace: Optional[dict] = None) -> None:
        """A run the seat cannot finish: give it back with a reason, never as answered.

        A run closed with no error reads to the person as finished with nothing done — the
        half-done run ENG-105 names. The lease is given back either way, so the next wake or a
        restart can pick the work up.

        The words follow what happened: the stop drains the turn in flight, so a step often
        lands just before the seat goes. Saying "nothing was written" then would be a lie
        about work the person can already see.
        """
        if posted:
            line = (f"The seat stopped while this run was still open ({why}). The last step it "
                    "posted was saved, so the work above is real; the rest was not written. "
                    "Ask again and it will pick the run up.")
        else:
            line = (f"The seat stopped while this run was still open ({why}), so nothing was "
                    "written for this step. Ask again and it will pick the run up.")
        record("run.stopped", run=run, reason=why, posted=posted)
        try:
            self.client.end(run, error=line, workspace=workspace)  # type: ignore[union-attr]
        except TalvanError as stop:
            log.debug("end %s as stopped: %s", run, stop.message)

    def _busy(self) -> bool:
        """Is a run in flight? An update on disk waits for this to go false (ENG-105)."""
        if self.status.active_runs():
            return True
        with self._threads_lock:
            return self._busy_locked()

    def _busy_locked(self) -> bool:
        """`_busy` for a caller already holding `_threads_lock`.

        Any entry counts, not only a live one: a thread is registered before it starts, and
        a restart taken in that window would exec out from under the run it just claimed.
        """
        return bool(self._threads)

    def _drain_workers(self, timeout: float) -> None:
        """Let a run in flight finish its step before anything is cancelled.

        A stop is not permission to throw a turn away: the model may be two calls from
        answering, and a turn killed here posts nothing. Waits up to `timeout` (launchd kills
        the job at ExitTimeOut, so the caller keeps it under that); whatever is still live
        after it is cancelled by the caller and ended with a plain reason.
        """
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            with self._threads_lock:
                live = [t for t in self._threads.values() if t.is_alive()]
            if not live:
                return
            time.sleep(0.1)
        with self._threads_lock:
            live = [t for t in self._threads.values() if t.is_alive()]
        if live:
            log.warning("%d run(s) still working after %.0fs; stopping them", len(live), timeout)

    def _note_update_pending(self, row: dict) -> None:
        """An update is on disk and a run is still in flight: say so, and wait."""
        record("update.pending", **row)
        self.status.set(update_pending=row)
        log.warning("the plugin changed on disk (%s -> %s); it is applied when the run in "
                    "flight ends", row.get("from_version") or "?", row.get("to_version") or "?")

    def _arm_stop_locked(self) -> None:
        """Arm one monotonic stop deadline, keeping the first (earliest) one set.

        The caller holds `_threads_lock`. The drain and the join both read this deadline, so a
        stop that arrives with a long-poll open still finishes inside launchd's ExitTimeOut.
        """
        budget = float(self.settings.stop_grace_seconds) + STOP_JOIN_SECONDS
        deadline = time.monotonic() + budget
        if self._stop_deadline is None or deadline < self._stop_deadline:
            self._stop_deadline = deadline

    def _abort_poll(self) -> None:
        """Close an open long-poll so a stop returns at once instead of waiting out 25 s."""
        if self.client is not None:
            self.client.cancel_work()

    def _claim_restart(self, pending: dict) -> bool:
        """Take the update now, in one step, or leave it pending (ENG-105).

        The watcher looks with `is_free` and then calls this; a wake claimed between the two
        would be killed by an exec it never saw coming, and an exec landing after `hermes
        talvan stop` would bring the seat back after the person put it down. So the decision
        and the commit are here, under the lock that claims runs, and the stop is armed
        before anything execs: from this point the poll loop puts back any wake it claims.
        """
        onto = str(pending.get("to_version") or "the code on disk")
        # The status is read before the run lock is taken, never under it. `Status` has a
        # lock of its own and a signal is handled on the main thread, which is often inside
        # a status write: reading the status while holding `_threads_lock` leaves the stop
        # handler waiting for the run lock and the claim waiting for the status lock, and
        # neither releases — the seat freezes and ignores the stop (ENG-105, review 4).
        # `_busy_locked` under the lock still decides, because every run is registered in
        # `_threads` before it starts and removed only after it has ended.
        runs_in_flight = self.status.active_runs()
        with self._threads_lock:
            if self._stop_signal is not None or self._stopping or self.stop_event.is_set():
                log.info("an update is on disk, but the seat is stopping; leaving it pending")
                return False
            if runs_in_flight or self._busy_locked():
                # A run was claimed after the watcher looked. It keeps its turn.
                return False
            self._stopping = True
            self._stopping_reason = f"restarting onto {onto} after an update"
            self._restart_onto = dict(pending)
            self._arm_stop_locked()
            self.stop_event.set()
        self._abort_poll()
        return True

    def _restart_for_update(self, pending: dict) -> None:
        """An update is claimed: say so and wait for the loop to bring the seat back.

        The exec itself happens in `run_forever`'s own thread, once the poll in flight has
        returned and put back any wake it claimed — a restart from this thread would race a
        clean exit and could leave the seat down.
        """
        onto = str(pending.get("to_version") or "the code on disk")
        log.info("the plugin changed on disk (%s -> %s); restarting onto it",
                 pending.get("from_version") or "?", onto)
        record("update.applied", **pending)
        self.status.set(update_pending=None)

    def refuse(self, exc: Refused) -> None:
        log.error("Talvan refused this token (%s). Re-link the seat and paste the new "
                  "token with `hermes talvan token`.", exc.message)
        self._refusal = exc.message
        self.status.set(state="refused", last_error=exc.message)
        self.stop_event.set()
        self.cancel_workers()

    # -- the loop ----------------------------------------------------------
    def run_forever(self, once: bool = False) -> int:
        configure_logging()
        if once:
            self.concurrency = 1
        if not self.acquire_lock():
            if once:
                return 0
            # The boot agent is the durable owner; a second copy (a manual run, a restart
            # that overlapped) waits instead of exiting, and takes over the moment the
            # holder goes away. Neither ever double-polls Talvan.
            log.info("waiting for the other supervisor to finish")
            while not self.stop_event.wait(15):
                if self.acquire_lock(quiet=True):
                    log.info("the other supervisor is gone; taking the long-poll")
                    break
            else:
                return 0
        self._install_signals()
        try:
            self.ensure_client()
        except secrets.TokenError as exc:
            log.error("%s", exc)
            self.status.set(state="no_token", last_error=str(exc))
            if once:
                return 4
            # A token can arrive while we wait (hermes talvan token); keep the seat parked.
            while not self.stop_event.wait(60):
                try:
                    self.ensure_client()
                    break
                except secrets.TokenError:
                    continue
        how = started_by()
        self.status.set(state="idle" if self.client else "no_token",
                        concurrency=self.concurrency, started_by=how,
                        stopped_at=None, stop_reason=None, update_pending=None)
        log.info("talvan seat up: %s as %s, %d slot(s), started by %s", self.settings.api_base,
                 self._token_source, self.concurrency, how)
        if how == "a terminal":
            log.warning("this seat was started by hand, so nothing starts it again when it "
                        "exits. `hermes talvan install-boot` makes launchd keep it running.")

        # Disk: a week of connect/setup runs and lane builds fills the machine until turns
        # die with no reason shown (ENG-287). Free what an older run left, and say how much.
        self.sweep_disk(why="start")

        if once:
            return self._run_once()

        # An update to the seat's own code, noticed while it runs: recorded, then applied when
        # no run is in flight (ENG-105). Never in --once, which is one wake and out.
        self._watcher = update_mod.UpdateWatcher(
            is_free=lambda: not self._busy(),
            claim=self._claim_restart,
            on_pending=self._note_update_pending,
            on_cleared=lambda: self.status.set(update_pending=None),
            on_ready=self._restart_for_update,
            interval=self.settings.update_check_seconds,
        )
        self._watcher.start()

        backoff = 1
        try:
            try:
                open_runs = self.open_runs()
            except Refused as exc:
                self.refuse(exc)
                open_runs = []
            for run in open_runs:
                if self.stop_event.is_set():
                    break
                while not self.stop_event.is_set():
                    if self._slots.acquire(timeout=0.5):
                        break
                else:
                    break
                log.info("re-attaching to open run %s", run)
                self._spawn(run)

            while not self.stop_event.is_set():
                if not self._slots.acquire(timeout=0.5):
                    continue
                try:
                    wake = self.client.work(self.settings.wait_seconds)  # type: ignore[union-attr]
                except Paused as exc:
                    self._slots.release()
                    log.warning("the seat is paused (%s); waiting 60s", exc.message)
                    self.status.set(state="paused", last_error=exc.message)
                    self.stop_event.wait(60)
                    self.status.set(state="idle")
                    continue
                except Refused as exc:
                    self._slots.release()
                    self.refuse(exc)
                    return 0
                except Transient as exc:
                    self._slots.release()
                    log.warning("long-poll failed (%s); retrying in %ds", _error_line(exc), backoff)
                    self.status.error(_error_line(exc), threshold=3)
                    self.stop_event.wait(backoff)
                    backoff = min(30, backoff * 2)
                    continue
                except TalvanError as exc:
                    self._slots.release()
                    log.error("long-poll refused: %s", _error_line(exc))
                    self.status.error(_error_line(exc), threshold=1)
                    self.stop_event.wait(30)
                    continue
                backoff = 1
                if not wake:
                    self._slots.release()
                    self.status.mark_idle()
                    continue
                run = str((wake.get("run") or {}).get("id") or "")
                task = str((wake.get("wake") or {}).get("task") or "")
                self.remember_task(run, task)
                self.remember_wake(run, wake.get("wake") or {})
                if not run:
                    self._slots.release()
                    log.warning("a wake without a run; ignoring")
                    continue
                if self.stop_event.is_set():
                    # The stop came while this long-poll was in flight, and the poll
                    # answered with a wake anyway. A turn started now could never
                    # post: the process that posts is on its way out. Seen
                    # 2026-12-14 15:48:54-57: `signal 15`, then `claimed agr_…`,
                    # then `talvan seat stopped`; the turn ran for nothing and the
                    # run sat open until it was closed by hand. Give it back at once
                    # with a plain reason, so the next start claims it.
                    self._slots.release()
                    self._put_back(run)
                    continue
                log.info("claimed %s: %s", run, task[:200])
                self.status.clear_error()
                self._spawn(run)  # the slot passes to the run's thread, or back on refusal
        finally:
            self.stop_event.set()
            self._abort_poll()
            if self._watcher is not None:
                self._watcher.stop()
            # Give a run in flight its chance to land the step it is on before cancelling it:
            # the whole point of ENG-105 is that a stop stops the seat, not the model's answer.
            # The drain and the join share the deadline armed when the stop was asked for; if a
            # caller only set stop_event, arm it now.
            deadline = self._stop_deadline
            if deadline is None:
                deadline = time.monotonic() + float(self.settings.stop_grace_seconds) + STOP_JOIN_SECONDS
            self._drain_workers(max(0.0, deadline - STOP_JOIN_SECONDS - time.monotonic()))
            self.cancel_workers()
            self._join_all(timeout=max(0.0, deadline - time.monotonic()))
            if self._refusal:
                self.status.set(state="refused", last_error=self._refusal, run=None,
                                stopped_at=now_iso(), stop_reason="Talvan refused the token")
            else:
                self.status.stop(self._stopping_reason or "it was stopped")
            with self._threads_lock:
                restart_onto = (None if self._stop_signal is not None
                                else self._restart_onto)
            if restart_onto is not None and not self._refusal:
                self.release_lock()
                # An update was claimed and no run is left: come back on the new code, from the
                # thread that owns the exit. A re-exec keeps the pid launchd knows and imports
                # every module fresh; if the exec fails, 75 is not a clean exit, so KeepAlive
                # starts the seat again (ENG-105).
                log.info("coming back on the updated code")
                try:
                    reexec()
                except OSError as exc:
                    log.error("could not restart onto the new code (%s); exiting so the boot "
                              "agent starts it", exc)
                    self.status.stop("an update was applied and the seat could not restart "
                                     f"itself: {exc}")
                    self._report_stopped()
                    os._exit(75)
            else:
                # Report while the single-instance lock is still held, so a second supervisor
                # cannot start and clear the stop mark before this process reports it.
                self._report_stopped()
                self.release_lock()
            log.info("talvan seat stopped")
        return 0

    def _report_stopped(self) -> None:
        """Tell Talvan this process is going away (ENG-130).

        Sent after the last run has ended, so nothing else from this process clears the mark.
        Never on an in-process update restart: the seat is not gone, and the next request would
        clear the mark at once anyway. A failed report is logged and never blocks the exit.
        """
        if self.client is None or self._refusal:
            return
        try:
            self.client.report_stopped()
        except Exception as exc:  # noqa: BLE001 - a failed report must never crash the exit
            log.warning("could not tell Talvan the seat is stopping: %s", _error_line(exc))

    def _put_back(self, run: str) -> None:
        """End a run claimed by a supervisor that is stopping, with a plain reason.

        The run has a lease and no turn; without this it stays open until the
        lease lapses and someone closes it. With the reason the session is queued
        again and the next start claims it.
        """
        log.info("put back %s: the seat is stopping", run)
        try:
            self.client.end(run, error="The seat was stopping when this run arrived, "  # type: ignore[union-attr]
                                       "so it was put back for the next start.")
        except TalvanError as exc:
            log.warning("could not put back %s: %s", run, _error_line(exc))

    def _run_once(self) -> int:
        """`--once`: drive what a previous process left open, then claim at most one wake."""
        assert self.client is not None
        try:
            try:
                open_runs = self.open_runs()
            except Refused as exc:
                self.refuse(exc)
                open_runs = []
            for run in open_runs:
                if self.stop_event.is_set():
                    break
                while not self.stop_event.is_set():
                    if self._slots.acquire(timeout=0.5):
                        break
                else:
                    break
                log.info("re-attaching to open run %s", run)
                self._spawn(run)
                self._join_all()
            if self.stop_event.is_set():
                return 0
            while not self.stop_event.is_set():
                if self._slots.acquire(timeout=0.5):
                    break
            else:
                return 0
            try:
                wake = self.client.work(self.settings.wait_seconds)
            except (Paused, Refused, TalvanError) as exc:
                self._slots.release()
                log.error("could not claim a wake: %s", _error_line(exc))
                if isinstance(exc, Refused):
                    self.refuse(exc)
                elif not isinstance(exc, Paused):
                    self.status.error(_error_line(exc), threshold=1)
                return 0
            if not wake:
                self._slots.release()
                self.status.mark_idle()
                return 0
            run = str((wake.get("run") or {}).get("id") or "")
            if not run:
                self._slots.release()
                return 0
            if self.stop_event.is_set():
                self._slots.release()
                self._put_back(run)
                return 0
            task = str((wake.get("wake") or {}).get("task") or "")
            self.remember_task(run, task)
            self.remember_wake(run, wake.get("wake") or {})
            log.info("claimed %s: %s", run, task[:200])
            self._spawn(run)
            self._join_all()
        finally:
            self.stop_event.set()
            self.cancel_workers()
            self._join_all(timeout=5)
            if self._refusal:
                self.status.set(state="refused", last_error=self._refusal, run=None)
            else:
                self.status.mark_idle()
            self._report_stopped()
            self.release_lock()
            log.info("talvan seat stopped")
        return 0

    def _on_signal(self, signum: int) -> None:
        """A signal means the seat is stopping (ENG-105).

        Not a cancel: a turn in flight may be one call from answering, and the poll loop
        drains it for `stop_grace_seconds` before cancelling.

        A signal also outranks an update. If the seat had already claimed a restart onto new
        code, the person asking it to stop wins, or the exec would bring it back after
        `hermes talvan stop`. The signal is recorded under the same lock that arms the
        restart, so a signal landing between that decision's check and its commit is either
        seen by the claim or cancels the armed restart — never overwritten (ENG-105).
        """
        with self._threads_lock:
            self._stop_signal = signum
            cancelled = self._restart_onto is not None
            self._restart_onto = None
            self._stopping = True
            self._stopping_reason = f"signal {signum}"
            self._arm_stop_locked()
        if cancelled:
            log.info("signal %s: the update restart is cancelled; the seat stays stopped", signum)
        log.info("signal %s: finishing the step in flight (up to %ss), then stopping",
                 signum, self.settings.stop_grace_seconds)
        self.stop_event.set()
        self._abort_poll()

    def _install_signals(self) -> None:
        def handler(signum, _frame):
            self._on_signal(signum)

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass


def main(once: bool = False, verbose: bool = False) -> int:
    settings = load_settings()
    configure_logging(verbose)
    return Seat(settings).run_forever(once=once)
