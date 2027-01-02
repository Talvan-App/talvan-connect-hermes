"""Run one ordinary Hermes turn and return its final message.

The turn is a real agent run in this profile: the same tools, the same memory,
the same model selection as a chat -- launched as ``hermes chat --oneshot`` with
the brief in a temp file, and read back through the stream-json protocol so no
human formatting has to be scraped.

This is deliberately *not* the OpenAI API server: Talvan's own reference runtime
talks to an OpenAI-compatible endpoint, but the point of a linked seat here is
that Hermes does the thinking, with its toolset.
"""

from __future__ import annotations

import json
import logging
import os
import select
import shlex
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import disk
from . import thinking
from .config import Settings

log = logging.getLogger("talvan-linked-seat")

# The ceiling bounds a whole turn; the idle values stop one that has gone quiet. A long turn that
# keeps making calls is left to finish (the issue's 20-minute implementation turn), and only a
# socket that sends nothing is stopped: 180 s between events once one has arrived, 600 s for the
# first (a cold model load or a long prompt sends nothing while it works).
DEFAULT_TIMEOUT = 3600
DEFAULT_IDLE = 180
DEFAULT_FIRST_EVENT = 600
_RESULT_GRACE_S = 10.0

# The session source the seat's turns are filed under. Hermes validates it against a closed
# vocabulary (`agent.session_source.SURFACES`) and the vocabulary changes between builds: `local`
# was accepted in 2026.9.24 and refused after the update, which failed every turn for an hour with
# "Gateway does not support source 'local'" — an error the seat cannot see coming. So the source is
# negotiated: ask for what the config names, then fall back through these in order.
DEFAULT_SOURCE = "cli"
SOURCE_FALLBACKS = ("cli", "oneshot", "tool")

# Where a tool's args name a file, for the progress line's "3 files".
_FILE_KEYS = ("path", "file_path", "filepath", "filename", "notebook_path")

Progress = Callable[[dict], None]

# The Hermes gateway refuses a turn before any session starts while it is restarting (draining a
# pending update, starting again, or briefly unreachable). These are not model failures: the
# seat waits for the gateway and tries the same turn again (ENG-294). A mid-turn `Gateway
# disconnected` is deliberately absent: its outcome is unknown, so it is never retried.
_GATEWAY_NOT_READY = (
    "gateway draining",
    "gateway starting",
    "gateway inaccessible",
    "gateway could not start",
    "gateway connection failed",
    "gateway connection timed out",
    "gateway bootstrap timed out",
    "gateway did not answer",
)


def gateway_unavailable(exc: object) -> bool:
    """Whether a turn failed because the Hermes gateway was restarting or unreachable.

    Reads a TurnError's message and stderr (or a plain string), so it classifies both a result
    carrying the gateway's error and a no-result turn whose stderr says why.
    """
    said = f"{exc}\n{getattr(exc, 'stderr', '') or ''}".lower()
    return any(marker in said for marker in _GATEWAY_NOT_READY)


def _gateway_line(stderr: str) -> str:
    """The stderr line that names the gateway, when there is one."""
    for line in reversed((stderr or "").splitlines()):
        if gateway_unavailable(line):
            return line.strip()[:240]
    return ""


class TurnError(RuntimeError):
    """The turn could not finish. ``partial`` is whatever it had produced when it stopped, so the
    seat can post the reasoning and the work already done instead of throwing them away.

    ``kind`` says whose failure it was, which is what decides whether the seat moves to the next
    model Talvan named: ``start`` (Hermes would not run at all), ``cancelled`` / ``ceiling`` /
    ``stalled`` (the seat stopped it) and ``no_result`` / ``failed`` (the model or its provider
    ended the turn). ``usage`` is the ledger Hermes wrote for the attempt, when it wrote one.
    """

    def __init__(self, message: str, stderr: str = "", code: Optional[int] = None,
                 partial: str = "", kind: str = "failed", minutes: int = 0,
                 usage: Optional[dict] = None, session_id: str = "", calls: int = 0,
                 gateway_wait: bool = False):
        self.stderr = stderr
        self.code = code
        self.partial = partial
        self.kind = kind
        self.minutes = minutes
        self.usage = dict(usage or {})
        # The Hermes thread this attempt was on, when the stream named it before stopping. A turn
        # that goes quiet leaves a thread behind; the seat needs its id to record it as dead.
        self.session_id = session_id
        # Tool calls observed before the turn failed: a turn that already did work must not be
        # replayed as though nothing ran.
        self.calls = int(calls or 0)
        # The step ceiling was reached while the seat was waiting out a restarting gateway, so no
        # model was called on that attempt (ENG-294).
        self.gateway_wait = bool(gateway_wait)
        super().__init__(message)


@dataclass
class TurnResult:
    text: str
    session_id: str = ""
    exit_code: int = 0
    duration_ms: int = 0
    error: str = ""
    stderr: str = ""
    events: int = 0
    # Hermes tool calls observed during this turn (stream `tool_use` events).
    calls: int = 0
    # Hermes' ``--usage-file`` ledger for this turn: the model that actually served it, its
    # tokens and its estimated cost. Empty when Hermes wrote none.
    usage: dict = field(default_factory=dict)
    # The model this turn was pinned to, when the order Talvan sent named one.
    asked_model: str = ""


def _hermes_base() -> list[str]:
    """The command that runs this Hermes install, from the plugin's own process."""
    override = os.environ.get("TALVAN_TURN_CMD")
    if override:
        return shlex.split(override)
    try:
        from hermes_cli.chat_launch import hermes_command  # type: ignore

        return hermes_command([])
    except Exception:
        return ["hermes"]


def hermes_argv(settings: Settings, query_file: str = "<brief>",
                extra: Optional[list[str]] = None, source: str = "",
                model: Optional[str] = None, provider: Optional[str] = None,
                usage_file: str = "", continue_name: str = "") -> list[str]:
    """The argv for one turn.

    ``model`` and ``provider`` pin the model Talvan's order names for this job; left out, the
    seat's own settings decide, exactly as before. ``usage_file`` is where Hermes writes the
    ledger the step's cost is read from. ``continue_name`` resumes the named Hermes session (and
    creates it on the first turn), so one Talvan session keeps one thread across wakes.
    """
    argv = _hermes_base()
    if usage_file:
        # A top-level flag: `hermes chat` does not take it, and it is the only thing that writes
        # the ledger. Before the subcommand, so the chat parser never sees it.
        argv += ["--usage-file", usage_file]
    args = [
        "chat",
        "--query-file", query_file,
        "--oneshot",
        "-Q",
        "--format", "stream-json",
        # Not `tool`: that source is excluded from every human-facing session list, so the seat's
        # own turns were invisible. `cli` puts them beside the owner's other conversations in the
        # session list. Hermes 2026.9.24 dropped `local` from the vocabulary it accepts here, so
        # the source is resolved by `run_turn`, not hardcoded.
        "--source", (source or getattr(settings, "session_source", "") or DEFAULT_SOURCE),
    ]
    if continue_name:
        args += ["--continue", continue_name, "--create-if-missing"]
    chosen_model = settings.model if model is None else model
    chosen_provider = settings.provider if provider is None else provider
    if chosen_model:
        args += ["-m", chosen_model]
    if chosen_provider:
        args += ["--provider", chosen_provider]
    if settings.toolsets:
        args += ["-t", settings.toolsets]
    if settings.cwd:
        args += ["--in", os.path.expanduser(settings.cwd)]
    if extra:
        args += list(extra)
    return argv + args


def _read_ledger(path: str) -> dict:
    """Hermes' ``--usage-file`` report, or ``{}`` when it wrote none.

    A turn that never reached the ledger is not a seat error: Hermes writes it best-effort and
    only for a run that settled, so a missing or half-written file simply reports nothing.
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}



def rename_session(session_id: str, title: str, timeout: float = 20.0) -> bool:
    """Give a turn's session a readable name. Best effort: a title is never worth failing a run."""
    if not session_id or not title:
        return False
    if os.environ.get("TALVAN_TURN_CMD"):
        # The turn command is a test stub, not a Hermes install; renaming is not part of
        # what the stub proves, and running it here would invoke the stub a second time.
        return False
    env = dict(os.environ)
    env["HERMES_HOME"] = env.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
    try:
        proc = subprocess.run(
            _hermes_base() + ["sessions", "rename", session_id, title[:100]],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, env=env, text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def run_turn(prompt: str, settings: Settings, cancel: Optional[threading.Event] = None,
             timeout: Optional[float] = None, idle: Optional[float] = None,
             first_event: Optional[float] = None,
             progress: Optional[Progress] = None,
             model: Optional[str] = None, provider: Optional[str] = None,
             continue_name: str = "", extra_env: Optional[dict] = None) -> TurnResult:
    """Run one turn, negotiating the session source when the gateway refuses the configured one.

    ``model`` and ``provider`` pin the model for this turn (the order Talvan sent); left out, the
    seat's own settings decide. ``extra_env`` is merged into the turn's environment (a coding
    seat's run token, workspace paths). ``continue_name`` continues that Hermes session by name.
    """
    wanted = (str(getattr(settings, "session_source", "") or "").strip() or DEFAULT_SOURCE)
    deadline = (time.monotonic() + float(timeout)) if timeout is not None else None
    last: Optional[TurnError] = None
    for source in [wanted, *[s for s in SOURCE_FALLBACKS if s != wanted]]:
        left = max(0.0, deadline - time.monotonic()) if deadline is not None else None
        try:
            return _run_once(prompt, settings, source, cancel=cancel, timeout=left, idle=idle,
                             first_event=first_event, progress=progress, model=model,
                             provider=provider, continue_name=continue_name, extra_env=extra_env)
        except TurnError as exc:
            if "does not support source" not in str(exc):
                raise
            last = exc
            log.warning("this gateway refuses the session source %r (%s); trying the next one",
                        source, exc)
    assert last is not None
    raise last


def _run_once(prompt: str, settings: Settings, source: str,
              cancel: Optional[threading.Event] = None, timeout: Optional[float] = None,
              idle: Optional[float] = None, first_event: Optional[float] = None,
              progress: Optional[Progress] = None,
              model: Optional[str] = None, provider: Optional[str] = None,
              continue_name: str = "", extra_env: Optional[dict] = None) -> TurnResult:
    """Run one turn. Raises TurnError when the turn produced no final message.

    The turn stops on silence, not on its length: ``idle`` seconds with no stream event once one
    has arrived, ``first_event`` seconds to the first one, and ``timeout`` as the hard ceiling.
    ``progress`` is called with ``{elapsed_seconds, calls, files}`` as events arrive, for the
    heartbeat to carry to Talvan; it never raises into the turn.
    """
    ceiling = float(timeout if timeout is not None else (settings.turn_timeout_seconds or DEFAULT_TIMEOUT))
    quiet_for = float(idle if idle is not None else
                      (getattr(settings, "turn_idle_seconds", 0) or DEFAULT_IDLE))
    quiet_start = float(first_event if first_event is not None else
                        (getattr(settings, "turn_first_event_seconds", 0) or DEFAULT_FIRST_EVENT))
    started = time.time()

    # A file, not stdin: the gateway client reads stdin for its own purposes and a
    # closed pipe can leave it waiting after the answer has already arrived.
    # The disk can be full here (ENG-287): say so in plain words and name the command that
    # fixes it, instead of letting an unhandled OSError kill the turn with no reason shown.
    def disk_error() -> TurnError:
        return TurnError(disk.disk_error_text(), kind="disk")

    made: list[str] = []
    try:
        fd, brief_path = tempfile.mkstemp(prefix="talvan-brief-", suffix=".md")
        made.append(brief_path)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(prompt)
        # The ledger this turn's model and cost are read from. Hermes overwrites it when the run
        # settles, and a turn that never settles leaves it empty, which reports nothing.
        usage_fd, usage_path = tempfile.mkstemp(prefix="talvan-usage-", suffix=".json")
        made.append(usage_path)
        os.close(usage_fd)
    except OSError as exc:
        for path in made:
            try:
                os.unlink(path)
            except OSError:
                pass
        if disk.looks_full(exc):
            raise disk_error() from None
        raise
    argv = hermes_argv(settings, query_file=brief_path, source=source, model=model,
                       provider=provider, usage_file=usage_path, continue_name=continue_name)

    env = dict(os.environ)
    env["HERMES_HOME"] = env.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
    env["TALVAN_TURN"] = "1"
    if extra_env:
        env.update({str(k): str(v) for k, v in extra_env.items() if v is not None})

    try:
        # Binary, unbuffered pipes: a TextIOWrapper reads ahead into its own buffer, so `select`
        # stops reporting lines that are already in userspace and a live stream would arrive in
        # bursts at EOF instead of as the model writes it. Reading the fd ourselves keeps every
        # event's arrival time, which is what the idle limit and the progress line measure.
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
        )
    except OSError as exc:
        for path in (brief_path, usage_path):
            try:
                os.unlink(path)
            except OSError:
                pass
        if disk.looks_full(exc):
            raise disk_error() from None
        raise TurnError(f"could not start the Hermes turn ({argv[0]}): {exc}", kind="start") from None

    stderr_lines: list[str] = []

    def drain() -> None:
        assert proc.stderr is not None
        fd = proc.stderr.fileno()
        pending_err = b""
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            pending_err += chunk
            while b"\n" in pending_err:
                raw, pending_err = pending_err.split(b"\n", 1)
                stderr_lines.append(raw.decode("utf-8", "replace").rstrip())
            del stderr_lines[:-200]

    drainer = threading.Thread(target=drain, name="talvan-turn-stderr", daemon=True)
    drainer.start()

    result: Optional[dict] = None
    text_parts: list[str] = []
    events = 0
    calls = 0
    files: set[str] = set()
    turn_session = ""
    stopped = ""
    stop_kind = ""
    stop_minutes = 0
    result_at: Optional[float] = None
    last_event = started
    seen_event = False

    def report() -> None:
        if progress is None:
            return
        try:
            progress({"elapsed_seconds": int(time.time() - started), "calls": calls,
                      "files": len(files)})
        except Exception:  # a status line is never worth stopping a turn for
            pass

    report()  # so the first heartbeat already says how long the turn has been going
    # A model that is thinking sends no events; the time gone must still move, so a small ticker
    # keeps the elapsed count fresh for the next heartbeat.
    ticker_done = threading.Event()

    def tick() -> None:
        while not ticker_done.wait(0.5):
            report()

    ticker = threading.Thread(target=tick, name="talvan-turn-progress", daemon=True)
    ticker.start()
    stdout_fd = proc.stdout.fileno() if proc.stdout is not None else -1
    pending = b""

    def handle(line: str) -> None:
        nonlocal result, result_at, last_event, seen_event, calls, events, turn_session
        line = line.strip()
        if not line:
            return
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        events += 1
        kind = event.get("type")
        if event.get("session_id"):
            # Named as soon as the turn starts, so a turn that later goes quiet still leaves
            # the id of the thread it was on.
            turn_session = str(event["session_id"])
        # `system/init` is written before the agent starts, so it is not proof the model is
        # alive: a cold load that follows still gets the longer first-event allowance.
        if kind != "system":
            last_event = time.time()
            seen_event = True
        if kind == "text" and event.get("text"):
            text_parts.append(str(event["text"]))
        elif kind == "tool_use":
            # Hermes' stream does not report model calls; a tool call is the honest sign of
            # one, so count those. The input names a file when the tool touches one.
            calls += 1
            args = event.get("input")
            if isinstance(args, dict):
                for key in _FILE_KEYS:
                    value = args.get(key)
                    if isinstance(value, str) and value.strip():
                        files.add(value.strip())
                        break
        elif kind == "result":
            result = event
            result_at = time.time()
        report()

    try:
        while True:
            if cancel is not None and cancel.is_set():
                stopped = "the Hermes turn was cancelled"
                stop_kind = "cancelled"
                break
            now = time.time()
            if now - started > ceiling:
                stopped = f"the Hermes turn was stopped at its {max(1, round(ceiling))}s ceiling"
                stop_kind = "ceiling"
                break
            if now - last_event > (quiet_for if seen_event else quiet_start):
                quiet = int(quiet_for if seen_event else quiet_start)
                stopped = (f"the Hermes turn sent nothing for {quiet}s" if seen_event
                           else f"the Hermes turn sent nothing for {quiet}s while starting")
                # A model that goes quiet is a model that failed: the seat moves on to the next
                # one Talvan named, and says on the step how long it waited.
                stop_kind = "stalled"
                stop_minutes = max(1, round(quiet / 60))
                break
            if result is not None and result_at and time.time() - result_at > _RESULT_GRACE_S:
                break  # the answer arrived; a lingering client is not worth waiting for
            wait = min(0.5, max(0.05, ceiling - (now - started)))
            ready, _, _ = select.select([stdout_fd], [], [], wait)
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(stdout_fd, 65536)
            if not chunk:
                break
            pending += chunk
            while b"\n" in pending:
                raw, pending = pending.split(b"\n", 1)
                handle(raw.decode("utf-8", "replace"))
        if pending.strip():
            handle(pending.decode("utf-8", "replace"))
    finally:
        ticker_done.set()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        drainer.join(timeout=2)
        ticker.join(timeout=1)
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        ledger = _read_ledger(usage_path)
        for path in (brief_path, usage_path):
            try:
                os.unlink(path)
            except OSError:
                pass

    stderr = "\n".join(stderr_lines[-40:])
    if stopped:
        # A stop is a slow model or a cancellation, not a disk failure: Hermes' error output
        # may mention a full disk (a file it read, a warning it logged) on a machine with room
        # to spare. Call it a disk problem only when the disk really is cramped.
        if stop_kind != "cancelled" and disk.cramped() and disk.looks_full(stderr):
            raise disk_error() from None
        partial = str((result or {}).get("text") or "".join(text_parts) or "").strip()
        raise TurnError(stopped, stderr=stderr, code=proc.returncode, partial=partial,
                        kind=stop_kind or "stopped", minutes=stop_minutes, usage=ledger,
                        session_id=turn_session, calls=calls)
    if result is None:
        if disk.looks_full(stderr):
            raise disk_error() from None
        # Only a refusal before any tool ran is the gateway restarting; a turn that already did
        # work is never replayed as though nothing happened (ENG-294).
        gateway = calls == 0 and gateway_unavailable(stderr)
        why = _gateway_line(stderr)
        message = (f"the Hermes turn failed: {why}" if gateway and why
                   else "the Hermes turn ended without a final message")
        raise TurnError(message, stderr=stderr,
                        code=proc.returncode, partial="".join(text_parts).strip(),
                        kind="gateway" if gateway else "no_result", usage=ledger,
                        session_id=turn_session, calls=calls)
    text = str(result.get("text") or "".join(text_parts) or "").strip()
    raw_error = str(result.get("error") or "").strip()
    reported_exit = result.get("exit_code")
    exit_code = int(reported_exit) if reported_exit is not None else int(proc.returncode or 0)
    # Only a turn that failed can have failed on the disk: an answer that arrived with exit 0
    # and no error is kept, whatever its stderr happens to mention.
    if (raw_error or exit_code != 0) and (disk.looks_full(stderr) or disk.looks_full(raw_error)):
        raise disk_error() from None
    if raw_error:
        partial = text if (calls > 0 and not thinking.provider_error(text, calls=calls)) else ""
        kind = "gateway" if calls == 0 and gateway_unavailable(raw_error) else "failed"
        raise TurnError(f"the Hermes turn failed: {raw_error}", stderr=stderr,
                        code=exit_code, partial=partial, kind=kind, usage=ledger,
                        session_id=turn_session, calls=calls)
    # A turn that failed on the model or its provider (a usage limit, rate limit, or raw API
    # refusal) is never an answer (ENG-109), even when Hermes exited 0 and put the refusal in
    # `text` instead of `error`, and even when the turn used a tool before it hit the limit.
    provider_why = thinking.provider_error(text, calls=calls, error=raw_error, ledger=ledger)
    if provider_why:
        raise TurnError(f"the model could not answer this turn: {provider_why}", stderr=stderr,
                        code=exit_code, partial="", kind="failed", usage=ledger,
                        session_id=turn_session, calls=calls)
    if exit_code != 0 and calls == 0:
        why = (text.splitlines()[0][:240] if text else f"exit code {exit_code}")
        # The model's own text is not evidence that the gateway is down: only stderr is.
        kind = "gateway" if gateway_unavailable(stderr) else "failed"
        raise TurnError(f"the Hermes turn failed: {why}", stderr=stderr,
                        code=exit_code, partial="", kind=kind, usage=ledger,
                        session_id=turn_session, calls=calls)
    return TurnResult(
        text=text,
        session_id=str(result.get("session_id") or turn_session or ""),
        exit_code=exit_code,
        duration_ms=int(result.get("duration_ms") or (time.time() - started) * 1000),
        error=raw_error,
        stderr=stderr,
        events=events,
        calls=calls,
        usage=ledger,
        asked_model=str(model or settings.model or ""),
    )
