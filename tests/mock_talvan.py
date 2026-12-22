"""A faithful-enough stand-in for Talvan's linked-seat routes (for tests).

Implements the wire shapes in crates/talvan-api-ai-agents/src/ai_agents/linked.rs:
auth, /work claim, /runs, /runs/{run}, /steps (commit + run calls), /resume,
/heartbeat (renew + cancel/steers), /end, and the /ai-agent-runtime doctor route.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional


class MockTalvan:
    def __init__(self, token: str = "tvr_test_token_1234", paused: bool = False):
        self.token = token
        self.paused = paused
        self.lock = threading.Lock()
        self.runs: dict[str, dict] = {}
        self.queued: list[dict] = []
        self.requests: list[tuple[str, str, dict | None]] = []
        self.steps: list[dict] = []
        self.heartbeats = 0
        self.heartbeat_bodies: list[dict] = []
        self.ended: list[str] = []
        self.ended_bodies: list[dict] = []
        # The seat's word on the way out (ENG-130), and failures for it to survive.
        self.stopped_reports: list[dict] = []
        self.stopped_failures: list[tuple[int, str]] = []
        # Raw replies for the stop route: (status, bytes, declared content-length or None).
        # A declared length longer than the bytes sent cuts the connection off mid-body.
        self.stopped_raw: list[tuple[int, bytes, Optional[int]]] = []
        # Make the next `end` attempts fail, so a test can prove a run is never closed as a plain
        # answer when its failed ending cannot be recorded (ENG-109).
        self.end_failures = 0
        self.resumed = 0
        self.work_failures: list[tuple[int, str]] = []
        # A test may hold the next /work answer until it has staged a stop (the
        # wake-arrives-while-stopping race): set `work_gate`; `work_waiting` goes
        # up once the request is in and blocked on it.
        self.work_gate: Optional[threading.Event] = None
        # Let this many /work requests through before the gate blocks later ones (a seat with
        # two slots: one run claimed and working, the other sitting in an open long-poll).
        self.work_gate_skip = 0
        self.work_waiting = threading.Event()
        self.started: list[dict] = []
        self.receipts: dict[str, dict] = {}
        # Lookups between jobs (ENG-64): the canned record, and the gate that refuses a read.
        self.lookup_issues: list[dict] = []
        self.lookup_issue: dict = {}
        self.lookup_comments: list[dict] = []
        self.lookup_next_cursor: Optional[str] = None
        self.lookup_refusal: Optional[tuple[int, dict]] = None
        self.lookups_made: list[str] = []
        # The team directory (ENG-170 follow-up) and the person's Needs-you list.
        self.agents_directory: dict = {
            "me": {"id": "agt_1", "handle": "fixer", "name": "Fixer"},
            "spawn_agents": True,
            "may_read_agents": True,
            "agents": [],
        }
        self.needs_you_rows: list[dict] = []
        self.needs_you_refusal: Optional[tuple[int, dict]] = None
        self.session: dict[str, Any] = {}
        self.sessions: dict[str, dict] = {}
        self.contexts: dict[str, dict] = {}
        self._queued_seq = 0
        self.turn_scripts: list[Callable[[dict], dict]] = []
        self.server: Optional[ThreadingHTTPServer] = None
        self.port = 0

    # -- setup ------------------------------------------------------------
    def queue_session(self, title: str, context: str = "", transcript: str = "",
                      tools: Optional[list] = None, steps: int = 0, step_results: bool = True,
                      run_id: Optional[str] = None, session_id: Optional[str] = None,
                      ask_held: bool = False, asker_id: str = "usr_1",
                      asker_name: str = "Priya", models: Optional[list] = None,
                      routes: Optional[dict] = None,
                      origin: Optional[dict] = None, task: str = "") -> dict:
        self._queued_seq += 1
        n = self._queued_seq
        session_id = session_id or ("ags_test" if n == 1 else f"ags_test_{n}")
        run_id = run_id or ("agr_test" if n == 1 else f"agr_test_{n}")
        session = {
            "id": session_id,
            "title": title,
            "steps": steps,
            "state": "working",
            "product": "tracker",
            "origin": origin if origin is not None else {"kind": "tracker_issue", "issue_id": "iss_1", "label": "ENG-412"},
            "state_reason": None,
            "asked_by": asker_id,
            "asker_name": asker_name,
            "ask_held": ask_held,
            "asker_relation": "owner" if asker_id == "usr_owner" else "member",
        }
        self.sessions[session_id] = session
        # The wake's whole ask; Talvan's real session title is its first line cut to 80.
        self.wake_tasks = getattr(self, "wake_tasks", {})
        self.wake_tasks[session_id] = task or title
        self.contexts[session_id] = {"context": context, "transcript": transcript,
                                     "tools": tools or [], "models": models,
                                     "routes": routes}
        if n == 1:
            self.session = session
            self._context = self.contexts[session_id]
        run = {"id": run_id, "seq": n, "state": "open", "session_id": session_id}
        self.queued.append(run)
        return run

    def fail_work(self, status: int = 502,
                  body: str = '{"title":"Error 502: Bad gateway"}', times: int = 1) -> None:
        """Make the next `times` long-polls fail with this status and body."""
        self.work_failures.extend([(status, body)] * max(0, int(times)))

    def open_run(self, run_id: str = "agr_live", session_id: Optional[str] = None) -> dict:
        """A run a previous process held, to test re-attach."""
        if not self.session:
            self.queue_session("Re-attach me")
            self.queued.clear()
        run = {"id": run_id, "seq": 3, "state": "open",
               "session_id": session_id or self.session.get("id")}
        self.runs[run["id"]] = run
        return run

    # -- lookups ----------------------------------------------------------
    def _run(self, run_id: str) -> Optional[dict]:
        run = self.runs.get(run_id)
        if run is None:
            run = next((r for r in self.queued if r.get("id") == run_id), None)
        return run

    def _session(self, run_id: str) -> dict:
        run = self._run(run_id) or {}
        session_id = run.get("session_id") or self.session.get("id")
        return self.sessions.get(session_id) or self.session

    def _context_for(self, run_id: str) -> dict:
        run = self._run(run_id) or {}
        session_id = run.get("session_id") or self.session.get("id")
        return self.contexts.get(session_id) or getattr(self, "_context", {})

    # -- server -----------------------------------------------------------
    def start(self) -> str:
        mock = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):  # silence
                pass

            def _json(self, status: int, payload: dict | None):
                body = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                if payload is not None:
                    self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _auth(self) -> bool:
                header = self.headers.get("authorization", "")
                if header != f"Bearer {mock.token}":
                    self._json(401, {"error": "unauthorized"})
                    return False
                if mock.paused:
                    self._json(403, {"error": "This agent is paused.", "code": "agent_paused"})
                    return False
                return True

            def _body(self) -> dict:
                length = int(self.headers.get("content-length") or 0)
                if not length:
                    return {}
                try:
                    return json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError:
                    return {}

            def do_GET(self):
                if not self._auth():
                    return
                with mock.lock:
                    mock.requests.append(("GET", self.path, None))
                    if self.path == "/v1/ai-agent-runtime":
                        return self._json(200, {"runtime": {"id": "rt_1", "name": "Test Mac"},
                                                 "agent": {"id": "agt_1", "name": "Fixer",
                                                           "handle": "fixer", "state": "active",
                                                           "runtime": "linked"}})
                    if self.path == "/v1/ai-agent-runtime/runs":
                        return self._json(200, {"runs": list(mock.runs.values())})
                    if self.path.startswith("/v1/ai-agent-runtime/runs/") and self.path.endswith("/receipt"):
                        # ENG-45: read from the stored rows, so an ended run is still readable.
                        run_id = self.path.split("/")[4]
                        if run_id not in mock.receipts:
                            return self._json(403, {"error": "No run of yours matches that id.",
                                                    "code": "not_your_run"})
                        return self._json(200, mock.receipts[run_id])
                    if self.path.startswith("/v1/ai-agent-runtime/runs/"):
                        run_id = self.path.split("/")[4]
                        run = mock.runs.get(run_id)
                        if not run:
                            return self._json(409, {"error": "This run's lease has gone; claim it again.",
                                                    "code": "run_closed"})
                        return self._json(200, mock.context_payload(run_id))
                    if self.path == "/v1/ai-agent-runtime/tracker/issues" or \
                            self.path.startswith("/v1/ai-agent-runtime/tracker/issues?"):
                        # ENG-64: a read with no run, no claim and no step.
                        if mock.lookup_refusal:
                            status, body = mock.lookup_refusal
                            return self._json(status, body)
                        mock.lookups_made.append("tracker_search_issues")
                        return self._json(200, {
                            "issues": mock.lookup_issues,
                            "next_cursor": mock.lookup_next_cursor,
                            "lookup": {"tool": "tracker_search_issues", "target": "the search"},
                        })
                    if self.path.startswith("/v1/ai-agent-runtime/tracker/issues/"):
                        if mock.lookup_refusal:
                            status, body = mock.lookup_refusal
                            return self._json(status, body)
                        mock.lookups_made.append("tracker_get_issue")
                        issue = dict(mock.lookup_issue)
                        return self._json(200, {
                            "issue": issue,
                            "comments": mock.lookup_comments,
                            "next_cursor": mock.lookup_next_cursor,
                            "lookup": {"tool": "tracker_get_issue",
                                       "target": issue.get("identifier") or "ENG-1"},
                        })
                    if self.path == "/v1/ai-agent-runtime/agents":
                        if mock.lookup_refusal:
                            status, body = mock.lookup_refusal
                            return self._json(status, body)
                        return self._json(200, mock.agents_directory)
                    if self.path == "/v1/ai-agent-runtime/needs-you" or self.path.startswith("/v1/ai-agent-runtime/needs-you?"):
                        if mock.needs_you_refusal:
                            status, body = mock.needs_you_refusal
                            return self._json(status, body)
                        return self._json(200, {"rows": mock.needs_you_rows,
                                                "more": False, "partial": []})
                return self._json(404, {"error": "not found"})

            def do_POST(self):
                if not self._auth():
                    return
                body = self._body()
                if self.path == "/v1/ai-agent-runtime/work" and mock.work_gate is not None:
                    allowed = False
                    with mock.lock:
                        if mock.work_gate_skip > 0:
                            mock.work_gate_skip -= 1
                            allowed = True
                    if not allowed:
                        mock.work_waiting.set()
                        mock.work_gate.wait(timeout=10)
                with mock.lock:
                    mock.requests.append(("POST", self.path, body))
                    if self.path == "/v1/ai-agent-runtime/stopped":
                        if mock.stopped_raw:
                            code, raw, declared = mock.stopped_raw.pop(0)
                            self.send_response(code)
                            self.send_header("content-type", "application/json")
                            self.send_header("content-length",
                                             str(len(raw) if declared is None else declared))
                            self.end_headers()
                            if raw:
                                self.wfile.write(raw)
                            if declared is not None and declared > len(raw):
                                self.close_connection = True
                            return
                        if mock.stopped_failures:
                            code, text = mock.stopped_failures.pop(0)
                            return self._json(code, json.loads(text) if text.startswith("{")
                                              else {"error": text})
                        mock.stopped_reports.append(body)
                        return self._json(200, {"stopped": True, "host": "Test Mac",
                                                "stopped_at": "2026-12-18T00:00:00Z"})
                    if self.path == "/v1/ai-agent-runtime/work":
                        if mock.work_failures:
                            code, text = mock.work_failures.pop(0)
                            return self._json(code, json.loads(text) if text.startswith("{")
                                              else {"error": text})
                        if not mock.queued:
                            return self._json(204, None)
                        run = mock.queued.pop(0)
                        mock.runs[run["id"]] = run
                        session = mock._session(run["id"])
                        wake = {"run": run, "seq": run["seq"], "session": session["id"],
                                "agent": "agt_1", "task": getattr(mock, "wake_tasks", {}).get(session["id"], session["title"]),
                                "asker": {"id": session.get("asked_by") or "usr_1",
                                          "name": session.get("asker_name") or "Priya"},
                                "owner": {"id": "usr_owner", "name": "Alex Maxwell"},
                                "ask_held": session.get("ask_held", False),
                                "product": "tracker",
                                "budget": {"unit": "steps", "run_cap": 40, "left": 33},
                                "refs": []}
                        return self._json(200, {"run": run, "wake": wake})
                    if self.path == "/v1/ai-agent-runtime/sessions":
                        mock.started.append(body)
                        mock.queue_session(str(body.get("prompt") or "a self-started ask"))
                        return self._json(201, {
                            "session": {"id": mock.session["id"], "title": mock.session["title"]},
                            "estimate": {"unit": "steps", "low_credits": 1, "high_credits": 3},
                        })
                    parts = self.path.strip("/").split("/")  # v1 ai-agent-runtime runs {run} verb
                    if len(parts) == 5 and parts[2] == "runs":
                        run_id, verb = parts[3], parts[4]
                        run = mock.runs.get(run_id)
                        if not run:
                            return self._json(409, {"error": "This run has ended.", "code": "run_closed"})
                        if verb == "heartbeat":
                            mock.heartbeats += 1
                            mock.heartbeat_bodies.append(body)
                            session = mock._session(run_id)
                            return self._json(200, {"state": session.get("state"), "reason": None,
                                                    "cancel": False, "steers": []})
                        if verb == "resume":
                            mock.resumed += 1
                            return self._json(200, {"none": True})
                        if verb == "end":
                            mock.ended.append(run_id)
                            mock.ended_bodies.append(body)
                            if mock.end_failures > 0:
                                mock.end_failures -= 1
                                return self._json(503, {"error": "temporarily unavailable"})
                            session = mock._session(run_id)
                            err = (body.get("error") or body.get("model_error") or "").strip()
                            if err and session.get("state") in ("queued", "working"):
                                session["state"] = "failed"
                                session["state_reason"] = err
                            mock.runs.pop(run_id, None)
                            return self._json(200, {"ok": True, **({"failed": True} if err else {})})
                        if verb == "steps":
                            return self._json(*mock.apply_step(run_id, body))
                return self._json(404, {"error": "not found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()

    # -- protocol bodies ---------------------------------------------------
    def context_payload(self, run_id: str = "agr_test") -> dict:
        session = dict(self._session(run_id))
        context = self._context_for(run_id)
        payload = {
            "run": {"id": run_id},
            "agent": {"id": "agt_1", "name": "Fixer", "handle": "fixer"},
            "asker": {"id": session.get("asked_by") or "usr_1",
                      "name": session.get("asker_name") or "Priya"},
            "owner": {"id": "usr_owner", "name": "Alex Maxwell"},
            "ask_held": session.get("ask_held", False),
            "session": session,
            "context": context.get("context", ""),
            "system": "You are an agent.",
            "transcript": context.get("transcript", ""),
            "tools": context.get("tools", []),
            "pending_calls": [],
            "budget": {"unit": "steps", "run_cap": 40, "left": 33 - int(session.get("steps") or 0)},
        }
        # How this job spends to think (ENG-74): the models on, and the order this job tries.
        # A server that sends neither is an older one, and the seat runs its own model.
        if context.get("models") is not None:
            payload["models"] = context["models"]
        if context.get("routes") is not None:
            payload["routes"] = context["routes"]
        return payload

    def apply_step(self, run_id: str, body: dict) -> tuple[int, dict]:
        session = self._session(run_id)
        step = int(body.get("step") or 0)
        expected = int(session.get("steps") or 0) + 1
        if step != expected:
            return 400, {"error": f"This session is at step {expected - 1}; send step {expected}."}
        calls = body.get("calls") or []
        self.steps.append({"run": run_id, "step": step, "text": body.get("text") or "",
                           "calls": calls, "note": body.get("note"),
                           "usage": body.get("usage"), "route": body.get("route"),
                           "outcome": body.get("outcome"),
                           "model_error": body.get("model_error")})
        session["steps"] = step
        results = []
        for call in calls:
            name = call.get("name")
            if name == "finish":
                session["state"] = "done"
            results.append({"call_id": call.get("id"), "name": name, "ok": True,
                            "output": {"call": name, "echo": call.get("input")}})
        if not calls:
            outcome = str(body.get("outcome") or "").strip().lower()
            model_error = str(body.get("model_error") or "").strip()
            if model_error or outcome in ("failed", "error"):
                session["state"] = "failed"
                session["state_reason"] = model_error or (body.get("text") or "")[:200]
            elif outcome in ("time_limit", "timeout", "timed_out"):
                session["state"] = "stopped"
            else:
                session["state"] = "done"
        done = session["state"] not in ("queued", "working")
        return 200, {"run": run_id, "state": session["state"], "reason": None,
                     "left": 33 - step, "results": results, "changes": [], "steers": [],
                     "pending_calls": [], "done": done}

    # -- assertions helpers ------------------------------------------------
    def step_bodies(self) -> list[dict]:
        return [dict(s) for s in self.steps]

    def paths(self) -> list[str]:
        return [p for _m, p, _b in self.requests]
