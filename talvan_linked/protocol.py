"""The linked-seat HTTP protocol, exactly as Talvan implements it.

Only the routes under /v1/ai-agent-runtime are reached, with one tvr_ token.
Nothing here decides anything: the token names a seat, Talvan reads the person
from the session, and every tool call runs on Talvan's side.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional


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
    if status in (401, 403):
        return Refused(status, message, code)
    if status == 409:
        return RunClosed(status, message, code or "run_closed")
    if status == 429 or status >= 500:
        return Transient(status, message, code)
    return TalvanError(status, message, code)


class Client:
    def __init__(self, base: str, token: str, timeout: float = 45.0):
        self.base = base.rstrip("/")
        self.token = token
        self.timeout = timeout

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
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
            reason = getattr(exc, "reason", exc)
            raise Transient(0, f"could not reach Talvan at {self.base}: {reason}") from None
        except json.JSONDecodeError as exc:
            raise Transient(0, f"Talvan did not answer with JSON: {exc}") from None

    def _get(self, path: str, timeout: Optional[float] = None):
        return self._request("GET", path, None, timeout)

    def _post(self, path: str, body: Optional[dict] = None, timeout: Optional[float] = None):
        return self._request("POST", path, body if body is not None else {}, timeout)

    # -- routes -----------------------------------------------------------
    def me(self) -> dict:
        _, data = self._get("/v1/ai-agent-runtime", timeout=15)
        return data or {}

    def receipt(self, run: str) -> dict:
        """What a run did, read from the stored rows rather than its lease, so a run that ended and
        gave its lease back is still readable (ENG-45). Takes a run (`agr_…`) or the session
        (`ags_…`) a delegated or self-started ask hands back, answered for its latest run."""
        _, data = self._get(f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}/receipt", timeout=30)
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
        """Long-poll. ``None`` on 204 (nothing due)."""
        _, data = self._post("/v1/ai-agent-runtime/work",
                             {"wait_seconds": max(1, min(25, int(wait_seconds)))},
                             timeout=max(45, wait_seconds + 30))
        return data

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
             note: Optional[str] = None) -> dict:
        body: dict[str, Any] = {"step": int(step), "text": text or "", "calls": list(calls or [])}
        if note:
            body["note"] = note
        # A step runs Talvan's tools; give it room.
        _, data = self._post(f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}/steps", body, timeout=180)
        return data or {}

    def heartbeat(self, run: str, wait_seconds: int = 0,
                  progress: Optional[dict] = None) -> dict:
        body: dict[str, Any] = {"wait_seconds": max(0, min(25, int(wait_seconds)))}
        # What the turn is doing, for the page's one line. An older server ignores it.
        if progress:
            body["progress"] = progress
        _, data = self._post(
            f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}/heartbeat",
            body,
            timeout=max(30, wait_seconds + 30),
        )
        return data or {}

    def end(self, run: str, error: Optional[str] = None) -> dict:
        """Give the run back. With ``error`` the session fails naming why it could not finish,
        instead of the turn vanishing; an older server ignores the field and ends politely."""
        body = {"error": str(error)[:400]} if error else {}
        _, data = self._post(f"/v1/ai-agent-runtime/runs/{urllib.parse.quote(run)}/end", body,
                             timeout=30)
        return data or {}
