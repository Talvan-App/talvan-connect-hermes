"""The linked-seat HTTP protocol, exactly as Talvan implements it.

Only the routes under /v1/ai-agent-runtime are reached, with one tvr_ token.
Nothing here decides anything: the token names a seat, Talvan reads the person
from the session, and every tool call runs on Talvan's side.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

from . import __version__


class TalvanError(RuntimeError):
    """A non-2xx answer, or no answer at all."""

    def __init__(self, status: int, body: str, code: str = ""):
        self.status = status
        self.body = body
        self.code = code
        super().__init__(f"{status} {body}".strip())

    @property
    def message(self) -> str:
        try:
            data = json.loads(self.body)
            if isinstance(data, dict):
                for key in ("error", "title", "detail"):
                    if data.get(key):
                        return str(data[key])[:300]
        except Exception:
            pass
        return self.body[:300] or f"HTTP {self.status}"


class Refused(TalvanError):
    """401/403 (other than agent_paused): the token is revoked or replaced."""


class Paused(TalvanError):
    """403 agent_paused: the seat is paused; wait it out."""


class RunClosed(TalvanError):
    """409 run_closed: the run or its lease is gone; stop working it."""


# The codes Talvan's lookup gate answers with (ENG-64). Each is a 403 (or a 429 for the rate cap)
# whose `error` is one plain sentence for a person, and none of them means the token is gone: a
# seat that reads these as `Refused` would stop itself for a switch somebody turned off.
GATE_CODES = frozenset({
    "lookups_off",           # the agent's "look things up between jobs" switch is off
    "no_tracker_read",       # the Tracker read tools are off for this agent
    "read_needs_approval",   # the read tool asks a person first; a lookup has nobody to ask
    "not_in_tracker",        # the agent doesn't work in Tracker at all
    "not_linked",            # not a linked seat
    "no_owner",              # no person for the seat to read as
    "lookup_rate_limited",   # more reads in a minute than a seat may make
})


class Blocked(TalvanError):
    """A gate said no: the read is not allowed right now, and it is not a revoked token.

    ``message`` is Talvan's own one sentence, which is the whole answer to show the model or the
    person; nothing here should stop the seat or make it wait and retry.
    """


class Transient(TalvanError):
    """5xx, 429, a timeout or a socket error: worth retrying."""


def classify(status: int, body: str) -> TalvanError:
    code = ""
    try:
        data = json.loads(body)
        if isinstance(data, dict):
            code = str(data.get("code") or "")
    except Exception:
        pass
    message = body
    try:
        data = json.loads(body)
        if isinstance(data, dict) and data.get("error"):
            message = str(data["error"])
    except Exception:
        pass
    if status == 403 and code == "agent_paused":
        return Paused(status, message, code)
    if code in GATE_CODES:
        # A gate, not a revoked token: the sentence is the whole answer and nothing retries it.
        return Blocked(status, message, code)
    if status in (401, 403):
        return Refused(status, message, code)
    if status == 409:
        return RunClosed(status, message, code or "run_closed")
    if status == 429 or status >= 500:
        return Transient(status, message, code)
    return TalvanError(status, message, code)


def _query(fields: Optional[dict] = None) -> str:
    """A lookup's query string, with nothing empty in it.

    `True` is sent as `true`: the route parses these with serde, which does not know Python's
    spelling, and an unreadable flag would turn `mine` into a 400 instead of an answer.
    """
    clean: dict[str, str] = {}
    for key, value in (fields or {}).items():
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            clean[key] = "true" if value else "false"
        elif isinstance(value, (list, tuple)):
            clean[key] = ",".join(str(v) for v in value if v not in (None, ""))
        else:
            clean[key] = str(value)
    return f"?{urllib.parse.urlencode(clean)}" if clean else ""


class Client:
    def __init__(self, base: str, token: str, timeout: float = 45.0):
        self.base = base.rstrip("/")
        self.token = token
        self.timeout = timeout
        # The long-poll is the one request a stop must be able to interrupt: it can sit open
        # for up to 25 s, and launchd kills the job at 30 s. `cancel_work` closes this
        # connection from the thread that asked the seat to stop (ENG-105).
        self._work_lock = threading.RLock()
        self._work_conn: Optional[http.client.HTTPConnection] = None
        self._work_cancel: Optional[threading.Event] = None

    # -- plumbing ---------------------------------------------------------
    def _url(self, path: str) -> str:
        return f"{self.base}{path if path.startswith('/') else '/' + path}"

    def _request(self, method: str, path: str, body: Optional[dict] = None,
                 timeout: Optional[float] = None) -> tuple[int, Optional[Any]]:
        data = None
        headers = {
            "authorization": f"Bearer {self.token}",
            "accept": "application/json",
            "user-agent": "hermes-talvan-linked-seat/0.1",
        }
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["content-type"] = "application/json"
        req = urllib.request.Request(self._url(path), data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read()
                if resp.status == 204 or not raw:
                    return resp.status, None
                return resp.status, json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            raise classify(exc.code, raw) from None
        except json.JSONDecodeError as exc:
            raise Transient(0, f"Talvan did not answer with JSON: {exc}") from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
                http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            raise Transient(0, f"could not reach Talvan at {self.base}: {reason}") from None
        except ValueError as exc:
            raise Transient(0, f"Talvan did not answer with readable JSON: {exc}") from None

    def _get(self, path: str, timeout: Optional[float] = None):
        return self._request("GET", path, None, timeout)

    def _post(self, path: str, body: Optional[dict] = None, timeout: Optional[float] = None):
        return self._request("POST", path, body if body is not None else {}, timeout)

    # -- routes -----------------------------------------------------------
    def me(self) -> dict:
        _, data = self._get("/v1/ai-agent-runtime", timeout=15)
        return data or {}

    def report_stopped(self) -> dict:
        """Tell Talvan this process is stopping (ENG-130).

        Talvan marks the machine disconnected at once, so an ask is refused in plain words
        instead of waiting on a seat that will never answer. No body is needed. An older server
        answers 404; the caller logs it and still exits.
        """
        _, data = self._post("/v1/ai-agent-runtime/stopped", {}, timeout=3)
        return data or {}

    def agents(self) -> dict:
        """The seat's readable team, from the team directory:
        ``{me, spawn_agents, may_read_agents, agents}``.

        Each agent row carries ``id``, ``handle``, ``name``, ``job``, ``state``, ``products``,
        ``accepts_delegation``, ``delegate_allowed`` and ``delegation_reason``. The same tvr_
        token reads it; an older Talvan answers 404.
        """
        _, data = self._get("/v1/ai-agent-runtime/agents", timeout=20)
        return data or {}

    def needs_you(self, limit: int = 50) -> dict:
        """What waits on the person: ``{rows, more, partial}`` (Needs-you slice 4).

        Read as the person the seat acts for. Rows come doors first, then reviews, then stuck
        runs, oldest wait first inside a group. Short timeout: this feeds `hermes talvan status`
        and must never hold it up.
        """
        _, data = self._get("/v1/ai-agent-runtime/needs-you" + _query({"limit": limit}), timeout=2.5)
        return data or {}

    def receipt(self, run: str) -> dict:
        """What a run did, read from the stored rows rather than its lease, so a run that ended and
        gave its lease back is still readable (ENG-45). Takes a run (`agr_…`) or the session
        (`ags_…`) a delegated or self-started ask hands back, answered for its latest run."""
        _, data = self._get(f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}/receipt", timeout=30)
        return data or {}

    # -- lookups, between jobs (ENG-64) -----------------------------------
    #
    # These need no run, no claim and no step: the tvr_ token is the whole credential, Talvan
    # reads the person from the seat, and every read is recorded in the agent's own activity.
    # A refusal comes back as `Blocked` with Talvan's one sentence, which is the answer.

    def issues(self, q: Optional[dict] = None) -> dict:
        """Search Tracker: ``{issues, next_cursor, lookup}``.

        Fields the route takes: ``q`` (words in the title or description), ``team``, ``project``,
        ``status``, ``assignee``, ``delegate``, ``updated_since``, ``label``, ``priority``,
        ``mine`` (the issues this agent filed or was handed), ``limit``, ``cursor``, ``space``.
        """
        path = "/v1/ai-agent-runtime/tracker/issues" + _query(q)
        _, data = self._get(path, timeout=30)
        return data or {}

    def issue(self, issue: str, comments: Optional[int] = None,
              cursor: Optional[str] = None, space: Optional[str] = None) -> dict:
        """One issue with its comments: ``{issue, comments, next_cursor, lookup}``.

        ``issue`` is an identifier (``ENG-64``), an id or a link.
        """
        path = ("/v1/ai-agent-runtime/tracker/issues/" + urllib.parse.quote(str(issue), safe="")
                + _query({"comments": comments, "cursor": cursor, "space": space}))
        _, data = self._get(path, timeout=30)
        return data or {}

    def start_session(self, prompt: str, product: Optional[str] = None,
                      label: Optional[str] = None) -> dict:
        """The seat starts its own run: Talvan opens the session as the person it acts for.

        Answers ``{session, estimate}``. The run itself is made when this seat's next long-poll
        claims it. A server without the route answers 404, which says "update Talvan".
        """
        body: dict[str, Any] = {"prompt": prompt}
        if product:
            body["product"] = product
        if label:
            body["label"] = label
        _, data = self._post("/v1/ai-agent-runtime/sessions", body, timeout=60)
        return data or {}

    def work(self, wait_seconds: int = 25) -> Optional[dict]:
        """Long-poll. ``None`` on 204 (nothing due), or when a stop cancels it.

        Unlike the other calls this uses an explicit connection so ``cancel_work`` can shut
        the socket down and make a stop return at once instead of waiting out the poll
        (ENG-105). A cancelled poll is not a network error: the caller is already stopping.
        """
        parsed = urllib.parse.urlsplit(self.base)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            _, data = self._post("/v1/ai-agent-runtime/work",
                                 {"wait_seconds": max(1, min(25, int(wait_seconds)))},
                                 timeout=max(45, wait_seconds + 30))
            return data
        wait = max(1, min(25, int(wait_seconds)))
        payload = json.dumps({"wait_seconds": wait}).encode("utf-8")
        timeout = max(45, wait_seconds + 30)
        cancel = threading.Event()
        cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = cls(parsed.hostname, parsed.port, timeout=timeout)
        path = (parsed.path.rstrip("/") if parsed.path and parsed.path != "/" else "") \
            + "/v1/ai-agent-runtime/work"
        headers = {
            "authorization": f"Bearer {self.token}",
            "accept": "application/json",
            "content-type": "application/json",
            "user-agent": "hermes-talvan-linked-seat/0.1",
        }
        with self._work_lock:
            self._work_cancel = cancel
        try:
            conn.connect()
            with self._work_lock:
                self._work_conn = conn
            if cancel.is_set():
                return None
            conn.request("POST", path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            if status < 200 or status >= 300:
                raise classify(status, raw.decode("utf-8", "replace"))
            if status == 204 or not raw:
                return None
            try:
                data = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise Transient(0, f"Talvan did not answer with JSON: {exc}") from None
            return data
        except (OSError, http.client.HTTPException, ValueError) as exc:
            if cancel.is_set():
                return None
            reason = getattr(exc, "reason", exc)
            raise Transient(0, f"could not reach Talvan at {self.base}: {reason}") from None
        finally:
            with self._work_lock:
                if self._work_conn is conn:
                    self._work_conn = None
                if self._work_cancel is cancel:
                    self._work_cancel = None
            try:
                conn.close()
            except OSError:
                pass

    def cancel_work(self) -> None:
        """Make an open long-poll return as soon as the stop has been asked for (ENG-105)."""
        with self._work_lock:
            conn = self._work_conn
            cancel = self._work_cancel
            if cancel is not None:
                cancel.set()
            sock = getattr(conn, "sock", None) if conn is not None else None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def open_runs(self) -> list[dict]:
        _, data = self._get("/v1/ai-agent-runtime/runs", timeout=20)
        runs = (data or {}).get("runs")
        return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []

    def context(self, run: str) -> dict:
        _, data = self._get(f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}", timeout=45)
        return data or {}

    def resume(self, run: str) -> dict:
        _, data = self._post(f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}/resume", {}, timeout=120)
        return data or {}

    def step(self, run: str, step: int, text: str = "", calls: Optional[list] = None,
             note: Optional[str] = None, usage: Optional[dict] = None,
             route: Optional[dict] = None, outcome: Optional[str] = None,
             model_error: Optional[str] = None) -> dict:
        body: dict[str, Any] = {"step": int(step), "text": text or "", "calls": list(calls or [])}
        if note:
            body["note"] = note
        # What this model turn cost on the seat's own key, and how it chose its model. Both are
        # optional and read field by field, so a report of the wrong shape never costs the step
        # its text and calls; an older server ignores them.
        if usage:
            body["usage"] = usage
        if route:
            body["route"] = route
        if outcome:
            body["outcome"] = outcome
        if model_error:
            body["model_error"] = str(model_error)[:400]
        # A step runs Talvan's tools; give it room.
        _, data = self._post(f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}/steps", body, timeout=180)
        return data or {}

    def heartbeat(self, run: str, wait_seconds: int = 0,
                  progress: Optional[dict] = None) -> dict:
        body: dict[str, Any] = {
            "wait_seconds": max(0, min(25, int(wait_seconds))),
            # Which build is running this run (ENG-126). An older server ignores it.
            "version": __version__,
        }
        # What the turn is doing, for the page's one line. An older server ignores it.
        if progress:
            body["progress"] = progress
        _, data = self._post(
            f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}/heartbeat",
            body,
            timeout=max(30, wait_seconds + 30),
        )
        return data or {}

    def end(self, run: str, error: Optional[str] = None,
            model_error: Optional[str] = None) -> dict:
        """Give the run back. With ``error`` the session fails naming why it could not finish,
        instead of the turn vanishing; ``model_error`` marks a model/provider failure so Talvan
        records it as a lost turn on the issue (ENG-109). An older server ignores unknown fields."""
        body: dict[str, Any] = {}
        err = error or model_error
        if err:
            body["error"] = str(err)[:400]
        if model_error:
            body["model_error"] = str(model_error)[:400]
        _, data = self._post(f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}/end", body,
                             timeout=30)
        return data or {}
