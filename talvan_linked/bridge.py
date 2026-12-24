"""The turn binding for the deferred tool bridge (ENG-218).

A seat wake used to carry every Talvan tool schema (45 tools, ~70 KB) and the turn answered by
writing a fenced JSON block that was posted after the turn ended. The bridge makes Talvan's tools
behave like any other tool in the Hermes loop: ``talvan_search`` finds a tool and its schema from
this run's catalogue, and ``talvan_call`` posts one step and returns its results in the same turn.

The supervisor writes one binding file per Hermes turn, at the moment the turn's stream names its
session, and removes it when the turn ends. The plugin's tools resolve their binding by the Hermes
session id the gateway dispatch passes to every handler (``session_id``). A handler on a session
with no live binding is refused in plain words and never posts anything.

The file lives under ``plugin-data/talvan-linked-seat/bindings/<session>.json`` (mode 0600) and
holds: the run id, the Talvan session id, the api base, where the token came from, the next free
step number, the run's tool catalogue (server-gated: never invented here), the call count and the
names called, a replay map for ``idempotency_key``, and whether Talvan closed the run. The step
number is allocated under a file lock so two calls in one turn never take the same step.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from . import notes

DEFAULT_SEARCH = 5
MAX_SEARCH = 25
MAX_CALLS = 12  # the same cap a fenced ```talvan block takes
WHY_MAX = 200
BINDING_VERSION = 1

# A Hermes session id is a file name here (`local-<hex>`, `s` in tests). Anything that could
# leave the bindings folder or hide a file is refused rather than sanitised.
_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

NO_BINDING = ("This Hermes session has no live Talvan run binding, so Talvan's tools cannot be "
              "reached from here. Nothing was sent to Talvan.")
AMBIGUOUS = ("This Hermes session matches more than one live Talvan run binding, so nothing was "
             "sent to Talvan. Answer without Talvan tools this turn.")


class BindingError(ValueError):
    """The binding file is missing something the bridge needs."""


# --------------------------------------------------------------------------- binding files

def bindings_dir() -> Path:
    from . import supervisor

    path = supervisor.data_dir() / "bindings"
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _safe_session(session_id: str) -> bool:
    sid = str(session_id or "")
    return bool(_SESSION_RE.match(sid)) and ".." not in sid


def binding_path(session_id: str) -> Path:
    return bindings_dir() / f"{session_id}.json"


def _lock_path(session_id: str) -> Path:
    return bindings_dir() / f"{session_id}.lock"


def _alive(pid: Any) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _locked(session_id: str):
    """One writer at a time on this session's binding (fcntl flock on a sibling lock file)."""
    path = _lock_path(session_id)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def write_binding(session_id: str, payload: dict) -> Path:
    """Write the binding atomically (0600): a reader never sees half a file."""
    if not _safe_session(session_id):
        raise BindingError(f"unsafe Hermes session id for a binding: {session_id!r}")
    path = binding_path(session_id)
    body = dict(payload)
    body["hermes_session"] = session_id
    body.setdefault("v", BINDING_VERSION)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(body, fh, ensure_ascii=False)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def _read_path(path: Path) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("run"):
        return None
    return data


def _all_bindings() -> list[dict]:
    out: list[dict] = []
    try:
        paths = sorted(bindings_dir().glob("*.json"))
    except OSError:
        return out
    for path in paths:
        data = _read_path(path)
        if data is not None:
            out.append(data)
    return out


def read_binding(session_id: str) -> Optional[dict]:
    if not _safe_session(session_id):
        return None
    return _read_path(binding_path(session_id))


def update_binding(session_id: str, change) -> Optional[dict]:
    """Apply ``change(binding) -> None`` under the lock and write the result back."""
    if not _safe_session(session_id):
        return None
    with _locked(session_id):
        data = read_binding(session_id)
        if data is None:
            return None
        change(data)
        write_binding(session_id, data)
        return data


def remove_binding(session_id: str, run: str = "") -> None:
    """Remove this turn's binding; with ``run``, only when it is still that run's.

    The check and the unlink happen under the session's lock, so a writer that is mid-post is
    never left writing into a file that has gone. The lock file itself is never removed: a
    second writer would create a new one and lock a different inode, and two turns would then
    hold "the same" lock at once.
    """
    if not _safe_session(session_id):
        return
    try:
        with _locked(session_id):
            data = read_binding(session_id)
            if run and data is not None and data.get("run") != run:
                return
            try:
                binding_path(session_id).unlink()
            except OSError:
                pass
    except OSError:
        pass


def prune_dead(keep: str = "") -> int:
    """Remove the bindings whose supervisor process is gone; a crash left them behind.

    Answers how many were removed. A binding whose process is alive is never touched, and
    ``keep`` names this turn's own session, which is written again after this runs.
    """
    removed = 0
    try:
        paths = sorted(bindings_dir().glob("*.json"))
    except OSError:
        return 0
    for path in paths:
        session_id = path.stem
        if not _safe_session(session_id) or session_id == keep:
            continue
        data = _read_path(path)
        if data is None or _alive(data.get("pid")):
            continue
        try:
            with _locked(session_id):
                # Read again under the lock: the owner may have written a live binding since.
                fresh = _read_path(path)
                if fresh is None or _alive(fresh.get("pid")):
                    continue
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        except OSError:
            continue
    return removed


def resolve(session_id: str, wait_ms: int = 0) -> tuple[Optional[dict], str]:
    """The live binding for this Hermes session, or (None, a plain sentence to answer with).

    The supervisor learns the session id from the turn's first stream event and writes the file
    then, so a tool call that lands in the first few milliseconds waits for it. A binding whose
    supervisor process is gone is a leftover from a crash and never used.
    """
    sid = str(session_id or "")
    if not _safe_session(sid):
        return None, NO_BINDING
    deadline = time.monotonic() + max(0, int(wait_ms or 0)) / 1000.0
    while True:
        matches = [b for b in _all_bindings()
                   if str(b.get("hermes_session") or "") == sid and _alive(b.get("pid"))]
        if len(matches) > 1:
            return None, AMBIGUOUS
        if len(matches) == 1:
            return matches[0], ""
        if time.monotonic() >= deadline:
            return None, NO_BINDING
        time.sleep(0.05)


def claim_step(session_id: str, names: list[str], count: int = 1,
               wait_ms: int = 0) -> tuple[Optional[int], Optional[dict], str]:
    """Take the next free Talvan step number for this run, under the binding's lock.

    Answers ``(step, binding, reason)``. ``reason`` is the sentence to answer with when there is
    no step to take.
    """
    if not _safe_session(session_id):
        return None, None, NO_BINDING
    deadline = time.monotonic() + max(0, int(wait_ms or 0)) / 1000.0
    while True:
        with _locked(session_id):
            data = read_binding(session_id)
            pid = (data or {}).get("pid")
            if data is not None and _alive(pid):
                step = int(data.get("next_step") or 1)
                # One step, however many calls it carries: Talvan counts a step, not a call.
                # Counting the calls here left the turn's answer asking for a step Talvan never
                # expected, and the run failed with a 400.
                data["next_step"] = step + 1
                data["calls"] = int(data.get("calls") or 0) + max(1, int(count))
                called = [str(n) for n in (data.get("called") or [])]
                called.extend(str(n) for n in names if n)
                data["called"] = called
                data["last_call_at"] = _now()
                write_binding(session_id, data)
                return step, data, ""
        if time.monotonic() >= deadline:
            return None, None, NO_BINDING
        time.sleep(0.05)


def record_result(session_id: str, step: int, calls: list[dict],
                  response: dict) -> Optional[dict]:
    """Keep what Talvan answered: replays for idempotency keys, whether the run is done."""
    rows = response.get("results") if isinstance(response, dict) else None
    rows = rows if isinstance(rows, list) else []

    def change(data: dict) -> None:
        data["next_step"] = max(int(data.get("next_step") or 1), int(step) + 1)
        replays = data.get("replays") if isinstance(data.get("replays"), dict) else {}
        for index, call in enumerate(calls):
            payload = call.get("input") if isinstance(call.get("input"), dict) else {}
            key = str(payload.get("idempotency_key") or "").strip()
            if not key:
                continue
            row = next((r for r in rows if isinstance(r, dict) and r.get("call_id") == call.get("id")),
                       rows[index] if index < len(rows) else None)
            if isinstance(row, dict):
                replays[key] = {"name": call.get("name"), "row": row}
        data["replays"] = replays
        if response.get("done"):
            data["done"] = True
        if response.get("state"):
            data["state"] = str(response.get("state"))

    return update_binding(session_id, change)


def set_next_step(session_id: str, step: int) -> None:
    """Bring the step counter back in line with Talvan after a post that did not land."""
    def change(data: dict) -> None:
        data["next_step"] = max(1, int(step))
    update_binding(session_id, change)


# --------------------------------------------------------------------------- the supervisor's view

class TurnBinding:
    """The supervisor's handle on one turn's binding file.

    ``open(session_id)`` writes the file when the turn's stream names its session; ``close()``
    reads the handler's changes back (step counter, calls, replays, done) and removes the file.
    """

    def __init__(self, *, run: str, session: str, api_base: str, tools: list[dict],
                 next_step: int, token_source: str = "", replays: Optional[dict] = None,
                 pid: Optional[int] = None):
        self.run = run
        self.session = session
        self.api_base = api_base
        self.tools = list(tools or [])
        self.next_step = int(next_step or 1)
        self.token_source = token_source
        self.replays = dict(replays or {})
        self.pid = int(pid or os.getpid())
        self.hermes_session = ""
        self.calls = 0
        self.called: list[str] = []
        self.done = False
        self.opened_at = ""

    def open(self, session_id: str) -> None:
        sid = str(session_id or "")
        if not _safe_session(sid):
            return
        # A turn that died left its binding behind; the leftovers of those turns go now.
        try:
            prune_dead(keep=sid)
        except OSError:
            pass
        self.hermes_session = sid
        self.opened_at = _now()
        try:
            write_binding(sid, {
                "run": self.run,
                "session": self.session,
                "api_base": self.api_base,
                "token_source": self.token_source,
                "pid": self.pid,
                "next_step": self.next_step,
                "tools": self.tools,
                "calls": 0,
                "called": [],
                "replays": self.replays,
                "done": False,
                "started_at": self.opened_at,
            })
        except (BindingError, OSError):
            self.hermes_session = ""

    def close(self) -> "TurnBinding":
        """Remove the file and keep what the handlers did with it."""
        sid = self.hermes_session
        if not sid:
            return self
        data = read_binding(sid)
        if data is not None and data.get("run") == self.run:
            self.next_step = max(self.next_step, int(data.get("next_step") or self.next_step))
            self.calls = int(data.get("calls") or 0)
            self.called = [str(n) for n in (data.get("called") or [])]
            if isinstance(data.get("replays"), dict):
                self.replays.update(data["replays"])
            self.done = bool(data.get("done"))
        remove_binding(sid, run=self.run)
        self.hermes_session = ""
        return self


# --------------------------------------------------------------------------- search

def _words(text: Any) -> list[str]:
    return re.findall(r"[a-z0-9_]+", str(text or "").lower())


def _schema_of(tool: dict) -> dict:
    schema = tool.get("schema")
    return schema if isinstance(schema, dict) else {}


def _has_why(tool: dict) -> bool:
    props = _schema_of(tool).get("properties")
    return isinstance(props, dict) and "why" in props


def _entry(tool: dict) -> dict:
    needs = _has_why(tool)
    return {
        "name": str(tool.get("name") or ""),
        "description": str(tool.get("description") or ""),
        "input": _schema_of(tool),
        "write": needs,
        "needs_why": needs,
    }


def search(catalogue: Iterable[Any], query: str, limit: int = DEFAULT_SEARCH) -> list[dict]:
    """Rank this run's tools by words in the name and description; an exact name hit comes first."""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = DEFAULT_SEARCH
    limit = max(1, min(MAX_SEARCH, limit))
    q = str(query or "").strip().lower()
    tokens = _words(q)
    if not q:
        return []
    scored: list[tuple[int, int, dict]] = []
    for order, tool in enumerate(catalogue or []):
        if not isinstance(tool, dict) or not tool.get("name"):
            continue
        name = str(tool["name"])
        low = name.lower()
        desc_raw = str(tool.get("description") or "")
        desc = desc_raw.lower()
        name_words = _words(low)
        score = 0
        if low == q:
            score = 1000
        else:
            if q in low:
                score += 200
            for token in tokens:
                if token in name_words:
                    score += 12
                elif len(token) >= 3 and token in low:
                    score += 8
                if token in desc:
                    score += 3
        if score <= 0:
            continue
        scored.append((-score, order, tool))
    scored.sort(key=lambda row: (row[0], row[1]))
    return [_entry(row[2]) for row in scored[:limit]]


# --------------------------------------------------------------------------- validation

def tools_by_name(catalogue: Iterable[Any]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for tool in catalogue or []:
        if isinstance(tool, dict) and tool.get("name"):
            out[str(tool["name"])] = tool
    return out


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(value: Any, wanted: str) -> bool:
    actual = _type_name(value)
    if wanted == "number":
        return actual in ("integer", "number")
    return actual == wanted


def _type_problem(key: str, value: Any, spec: dict) -> str:
    allowed = spec.get("type")
    if isinstance(allowed, str):
        allowed = [allowed]
    if not isinstance(allowed, list) or not allowed:
        return ""
    # A schema with alternatives (`anyOf`/`oneOf`) says "one of these", not one plain type.
    if any(k in spec for k in ("anyOf", "oneOf")):
        return ""
    if any(_matches_type(value, str(t)) for t in allowed):
        return ""
    return (f"field `{key}` should be {' or '.join(str(t) for t in allowed)}, "
            f"not {_type_name(value)}.")


def _check_schema(label: str, payload: dict, schema: dict,
                  satisfied: tuple[str, ...] = ()) -> list[str]:
    problems: list[str] = []
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = schema.get("required") if isinstance(schema.get("required"), list) else []
    for field in required:
        if field not in payload and field not in satisfied:
            problems.append(f"{label}: missing required field `{field}`.")
    lower = {str(k).casefold(): str(k) for k in props}
    for key in payload:
        if key in props:
            continue
        if schema.get("additionalProperties") is False:
            if str(key).casefold() in lower:
                problems.append(f"{label}: key `{key}` should be `{lower[str(key).casefold()]}`.")
            else:
                takes = ", ".join(f"`{k}`" for k in sorted(props)) or "no fields"
                problems.append(f"{label}: unknown field `{key}` (it takes {takes}).")
    for key, value in payload.items():
        spec = props.get(key)
        if isinstance(spec, dict):
            said = _type_problem(str(key), value, spec)
            if said:
                problems.append(f"{label}: {said}")
    return problems


def normalise_calls(args: dict) -> tuple[list[dict], str]:
    """The requested calls as ``[{id, name, input, why, why_too_long}]`` or a refusal sentence."""
    raw_list = args.get("calls")
    if raw_list is not None:
        if not isinstance(raw_list, list) or not raw_list:
            return [], '`calls` must be a non-empty list of {"name", "input", "why"} objects.'
        entries = raw_list
    else:
        name = str(args.get("name") or "").strip()
        if not name:
            return [], ('Which Talvan tool? Pass {"name": "...", "input": {...}, "why": "..."} '
                        'or a "calls" list.')
        entries = [{"name": name, "input": args.get("input"), "why": args.get("why")}]
    calls: list[dict] = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            return [], f"calls[{index}] is not an object."
        name = str(entry.get("name") or "").strip()
        if not name:
            return [], f"calls[{index}] has no name."
        payload = entry.get("input")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            return [], f"calls[{index}] ({name}): `input` must be a JSON object."
        raw_why = entry.get("why")
        if raw_why in (None, ""):
            raw_why = payload.get("why")
        line = str(raw_why).splitlines()[0].strip() if raw_why not in (None, "") else ""
        calls.append({
            "id": f"call_{index}",
            "name": name,
            "input": payload,
            "why": line[:WHY_MAX],
            "why_too_long": len(line) > WHY_MAX,
        })
    return calls, ""


def _slim_tools(catalogue: Iterable[Any]) -> list[dict]:
    """The catalogue without its `why` field, so notes.preflight does not report a missing why
    twice: the bridge asks for that itself, in Talvan's own words."""
    out: list[dict] = []
    for tool in catalogue or []:
        if not isinstance(tool, dict):
            continue
        schema = dict(_schema_of(tool))
        props = schema.get("properties")
        if isinstance(props, dict):
            schema["properties"] = {k: v for k, v in props.items() if k != "why"}
        out.append({"name": tool.get("name"), "schema": schema})
    return out


def validate_calls(calls: list[dict], catalogue: Iterable[Any]) -> list[str]:
    """Every problem Talvan would refuse these calls for, checked locally before anything posts."""
    problems: list[str] = []
    by_name = tools_by_name(catalogue)
    for call in calls:
        label = f"{call.get('id')} ({call.get('name')})"
        entry = by_name.get(str(call.get("name")))
        if entry is None:
            problems.append(f"{label}: this run has no tool named `{call.get('name')}`. Call "
                            "talvan_search to see the tools it may use.")
            continue
        # A top-level `why` is the one every write takes (the tool's own schema names it too).
        satisfied = ("why",) if call.get("why") else ()
        problems.extend(_check_schema(label, call.get("input") or {}, _schema_of(entry), satisfied))
        if _has_why(entry):
            if not call.get("why"):
                problems.append(f"{label}: Say in one line why this is done: pass `why`, at most "
                                f"{WHY_MAX} characters. A person reads it on the card.")
            elif call.get("why_too_long"):
                problems.append(f"{label}: `why` is longer than {WHY_MAX} characters; give one "
                                "line, at most 200 characters. A person reads it on the card.")
    # The note shape (ENG-77): one line, a short body, identifiers in details. Talvan's own check.
    for said in notes.preflight(calls, _slim_tools(catalogue)):
        problems.append(said)
    return problems


def call_body(calls: list[dict], catalogue: Iterable[Any] = ()) -> list[dict]:
    """The wire shape Talvan's step body takes: ``{id, name, input, why}``.

    A write whose schema carries a ``why`` field gets the call's one-line why inside the input
    as well, so a tool that requires it there receives it.
    """
    by_name = tools_by_name(catalogue)
    out: list[dict] = []
    for c in calls:
        payload = dict(c.get("input") or {})
        entry = by_name.get(str(c.get("name")))
        props = _schema_of(entry).get("properties") if entry else {}
        if (c.get("why") and isinstance(props, dict) and "why" in props
                and not str(payload.get("why") or "").strip()):
            payload["why"] = c["why"]
        out.append({"id": c["id"], "name": c["name"], "input": payload, "why": c.get("why") or ""})
    return out


def split_replays(calls: list[dict], binding: dict) -> tuple[dict[int, dict], list[int]]:
    """Which calls this binding already ran (by idempotency_key) and which are new.

    Answers ``({index: stored_row}, [index...])`` with 0-based indexes into ``calls``. A stored
    row is only replayed for the same tool and the same key.
    """
    replays = binding.get("replays") if isinstance(binding.get("replays"), dict) else {}
    cached: dict[int, dict] = {}
    fresh: list[int] = []
    for index, call in enumerate(calls):
        payload = call.get("input") if isinstance(call.get("input"), dict) else {}
        key = str(payload.get("idempotency_key") or "").strip()
        stored = replays.get(key) if key else None
        if isinstance(stored, dict) and stored.get("name") == call.get("name") \
                and isinstance(stored.get("row"), dict):
            cached[index] = dict(stored["row"])
        else:
            fresh.append(index)
    return cached, fresh
