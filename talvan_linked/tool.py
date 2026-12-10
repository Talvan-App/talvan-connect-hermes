"""The one tool the plugin gives the model: is the seat alive?"""

from __future__ import annotations

import json
from typing import Any

from . import boot, secrets, supervisor
from .config import load_settings
from .protocol import Client


def collect(deep: bool = False) -> dict[str, Any]:
    status = supervisor.read_status()
    settings = load_settings()
    out: dict[str, Any] = {
        "seat": status or {"state": "never started"},
        "process": {
            "pid": status.get("pid"),
            "alive": supervisor.pid_alive(status.get("pid")),
            "supervisor_running": supervisor.pid_alive(status.get("pid")) and status.get("state") not in ("stopped",),
        },
        "boot": boot.status(),
        "personal_agent": {
            "on": settings.personal_agent,
            "owner_id": settings.owner_id,
            "owner_names": settings.owner_names,
        },
        "pending_asks": supervisor.list_pending(),
        "recent_events": supervisor.read_events(limit=20),
    }
    try:
        token, source = secrets.read_token(supervisor.data_dir())
        out["token"] = {"present": True, "source": source, "hint": secrets.redact(token)}
    except secrets.TokenError as exc:
        out["token"] = {"present": False, "error": str(exc)}
    if deep:
        try:
            settings = load_settings()
            client = Client(settings.api_base, secrets.read_token(supervisor.data_dir())[0])
            out["talvan"] = client.me()
        except Exception as exc:  # noqa: BLE001 - a status tool must never raise
            out["talvan"] = {"error": str(exc)}
    return out


def status_handler(args: dict | None = None) -> str:
    try:
        return json.dumps(collect(deep=bool((args or {}).get("deep"))), indent=2, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"could not read the talvan seat: {exc}"})
