"""A faithful-enough stand-in for Talvan's linked-seat routes (for tests).

Implements the wire shapes in crates/talvan-api-ai-agents/src/ai_agents/linked.rs:
auth, /work claim, /runs, /runs/{run}, /steps (commit + run calls), /resume,
/heartbeat (renew + cancel/steers), /end, and the /ai-agent-runtime doctor route.
"""

from __future__ import annotations

import json
import threading
import time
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
        self.resumed = 0
        self.started: list[dict] = []
        self.receipts: dict[str, dict] = {}
        self.session: dict[str, Any] = {}
        self.turn_scripts: list[Callable[[dict], dict]] = []
        self.server: Optional[ThreadingHTTPServer] = None
        self.port = 0

    # -- setup ------------------------------------------------------------
    def queue_session(self, title: str, context: str = "", transcript: str = "",
                      tools: Optional[list] = None, steps: int = 0, step_results: bool = True) -> dict:
        session = {
            "id": "ags_test",
            "title": title,
            "steps": steps,
            "state": "working",
            "product": "tracker",
            "origin": {"kind": "tracker_issue", "issue_id": "iss_1", "label": "ENG-412"},
            "state_reason": None,
        }
        self.session = session
        self._context = {"context": context, "transcript": transcript, "tools": tools or []}
        run = {"id": "agr_test", "seq": 1, "state": "open", "session_id": session["id"]}
        self.queued.append(run)
        return run

    def open_run(self) -> dict:
        """A run a previous process held, to test re-attach."""
        if not self.session:
            self.queue_session("Re-attach me")
            self.queued.clear()
        run = {"id": "agr_live", "seq": 3, "state": "open", "session_id": self.session.get("id")}
        self.runs[run["id"]] = run
        return run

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
                        return self._json(200, mock.context_payload())
                return self._json(404, {"error": "not found"})

            def do_POST(self):
                if not self._auth():
                    return
                body = self._body()
                with mock.lock:
                    mock.requests.append(("POST", self.path, body))
                    if self.path == "/v1/ai-agent-runtime/work":
                        if not mock.queued:
                            return self._json(204, None)
                        run = mock.queued.pop(0)
                        mock.runs[run["id"]] = run
                        wake = {"run": run, "seq": run["seq"], "session": mock.session["id"],
                                "agent": "agt_1", "task": mock.session["title"],
                                "asker": {"id": "usr_1", "name": "Priya"}, "product": "tracker",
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
                            return self._json(200, {"state": mock.session["state"], "reason": None,
                                                    "cancel": False, "steers": []})
                        if verb == "resume":
                            mock.resumed += 1
                            return self._json(200, {"none": True})
                        if verb == "end":
                            mock.ended.append(run_id)
                            mock.ended_bodies.append(body)
                            mock.runs.pop(run_id, None)
                            return self._json(200, {"ok": True})
                        if verb == "steps":
                            return self._json(*mock.apply_step(body))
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
    def context_payload(self) -> dict:
        session = dict(self.session)
        return {
            "run": {"id": "agr_test"},
            "agent": {"id": "agt_1", "name": "Fixer", "handle": "fixer"},
            "asker": {"id": "usr_1", "name": "Priya"},
            "session": session,
            "context": self._context.get("context", ""),
            "system": "You are an agent.",
            "transcript": self._context.get("transcript", ""),
            "tools": self._context.get("tools", []),
            "pending_calls": [],
            "budget": {"unit": "steps", "run_cap": 40, "left": 33 - int(session.get("steps") or 0)},
        }

    def apply_step(self, body: dict) -> tuple[int, dict]:
        step = int(body.get("step") or 0)
        expected = int(self.session.get("steps") or 0) + 1
        if step != expected:
            return 400, {"error": f"This session is at step {expected - 1}; send step {expected}."}
        calls = body.get("calls") or []
        self.steps.append({"step": step, "text": body.get("text") or "", "calls": calls})
        self.session["steps"] = step
        results = []
        for call in calls:
            name = call.get("name")
            if name == "finish":
                self.session["state"] = "done"
            results.append({"call_id": call.get("id"), "name": name, "ok": True,
                            "output": {"call": name, "echo": call.get("input")}})
        if not calls:
            self.session["state"] = "done"
        done = self.session["state"] not in ("queued", "working")
        return 200, {"run": "agr_test", "state": self.session["state"], "reason": None,
                     "left": 33 - step, "results": results, "changes": [], "steers": [],
                     "pending_calls": [], "done": done}

    # -- assertions helpers ------------------------------------------------
    def step_bodies(self) -> list[dict]:
        return [dict(s) for s in self.steps]

    def paths(self) -> list[str]:
        return [p for _m, p, _b in self.requests]
