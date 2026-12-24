"""Settings for the Talvan linked seat.

Defaults come from plugin.yaml's config_schema; a person's edits land in
config.yaml under ``plugins.entries.talvan-linked-seat.settings`` (written by
``hermes plugins config`` or ``ctx.set_config``). Environment variables win so a
test or a one-off run can point at a mock without touching config.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

PLUGIN_ID = "talvan-linked-seat"
DEFAULTS: dict[str, Any] = {
    "api_base": "https://api.talvan.app",
    "wait_seconds": 25,
    "heartbeat_seconds": 25,
    "turn_timeout_seconds": 3600,
    "turn_idle_seconds": 180,
    "turn_first_event_seconds": 600,
    "max_steps_per_wake": 12,
    # How long a run in flight gets to finish its step when the seat is asked to stop: a
    # launchd restart, `hermes talvan restart`, an update to its own code. launchd kills the
    # job at ExitTimeOut (30 s), so this must stay under it. A run still working after this
    # is cancelled and ended with a plain reason, never closed as if it had answered (ENG-105).
    "stop_grace_seconds": 20,
    # How often the seat looks at its own plugin tree for a change on disk, so an update that
    # lands mid-ask is applied when the run ends instead of killing it (ENG-105).
    "update_check_seconds": 5,
    # How many runs this seat drives at once. Each slot holds its own long-poll and its own
    # heartbeat, so a long turn in one slot never delays a claim in another. 1 is a serial seat;
    # the cap keeps one machine from claiming more work than it can think about.
    "concurrency": 4,
    "model": "",
    "provider": "",
    "toolsets": "",
    "cwd": "",
    # The coding seat: checkouts under lanes_dir (lane1, lane2 ...) are claimed one per run.
    # Empty keeps the single `cwd` behaviour above.
    "lanes_dir": "",
    # The name Talvan's page shows for the machine a workspace runs on. Empty uses the hostname.
    "workspace_host": "",
    # Continue the same Hermes thread for a Talvan session (hermes chat --continue <name>).
    "thread_continue": False,
    # Deferred tool bridge (ENG-218): the wake stops pasting Talvan's tool catalogue; the turn
    # reaches tools with talvan_search and talvan_call, which return Talvan's results in the
    # same turn. Off restores the pasted catalogue and the fenced ```talvan block.
    "tool_bridge": True,
    # Whose agent this is. A personal seat holds the owner's files, memory and shell, so a wake
    # asked by anyone else is refused and recorded for the owner instead of being run.
    "personal_agent": False,
    "owner_id": "",
    # Comma-separated display names, used only when owner_id is empty. A name is weaker than an
    # id (anyone can set a display name), so pin owner_id once a wake has recorded the owner's id.
    "owner_names": "",
    # How the owner is named to somebody else when a reply is held ("I can pass that to …").
    # Empty reads as "the owner". Set it only to a first name or a role you are happy for
    # colleagues to see.
    "owner_display_name": "",
    # Optional: a SQLite sidecar of page scope labels (slug, scope, sensitivity), used by the
    # brain_labels() helper and by seats that label their own memory. Empty means the labels
    # come only from Talvan's session scope; a reply that declares an unlabelled page is held.
    "labels_db": "",
    # What a personal seat does with an ask from someone else (ENG-51). Talvan's own gate is the
    # real one once it lands; this decides what the seat does meanwhile.
    #   refuse - today's behaviour: the wake is not run at all, and the ask is queued for the owner.
    #   draft  - the wake runs with everything the owner has, and the reply is held: the asker
    #            gets one sentence, the owner gets the draft. Grants in grants_path can release a
    #            reply without anyone pressing anything.
    "release_mode": "refuse",
    # Who, in draft mode, may wake this seat at all. Ids or display names, comma-separated; "*"
    # means everyone whose ask reaches the seat. Empty means nobody: the feature is on, and closed,
    # which is the right shipping default for a gate nobody has configured yet.
    "draft_for": "",
    # Optional `-t` list for a turn that somebody else asked for. Leave empty to use the seat's own
    # toolsets; set it (e.g. "web,memory") to keep a colleague's ask away from the terminal.
    "guest_toolsets": "",
    # Standing grants, keyed by asker: {"grants": [{"person_id": "usr_…", "kinds": [], "labels":
    # ["project:talvan"], "until": "2027-01-01"}]}. An empty list means the owner decides every time.
    "grants_path": "",
    "session_source": "cli",
}

ENV_OVERRIDES = {
    "api_base": "TALVAN_API_BASE",
    "wait_seconds": "TALVAN_WAIT_SECONDS",
    "heartbeat_seconds": "TALVAN_HEARTBEAT_SECONDS",
    "turn_timeout_seconds": "TALVAN_TURN_TIMEOUT",
    "turn_idle_seconds": "TALVAN_TURN_IDLE",
    "turn_first_event_seconds": "TALVAN_TURN_FIRST_EVENT",
    "max_steps_per_wake": "TALVAN_MAX_STEPS",
    "stop_grace_seconds": "TALVAN_STOP_GRACE",
    "update_check_seconds": "TALVAN_UPDATE_CHECK_SECONDS",
    "concurrency": "TALVAN_CONCURRENCY",
    "model": "TALVAN_TURN_MODEL",
    "provider": "TALVAN_TURN_PROVIDER",
    "toolsets": "TALVAN_TURN_TOOLSETS",
    "cwd": "TALVAN_TURN_CWD",
    "lanes_dir": "TALVAN_LANES_DIR",
    "workspace_host": "TALVAN_WORKSPACE_HOST",
    "thread_continue": "TALVAN_THREAD_CONTINUE",
    "tool_bridge": "TALVAN_TOOL_BRIDGE",
    "personal_agent": "TALVAN_PERSONAL_AGENT",
    "owner_id": "TALVAN_OWNER_ID",
    "owner_names": "TALVAN_OWNER_NAMES",
    "owner_display_name": "TALVAN_OWNER_DISPLAY_NAME",
    "labels_db": "TALVAN_LABELS_DB",
    "release_mode": "TALVAN_RELEASE_MODE",
    "draft_for": "TALVAN_DRAFT_FOR",
    "guest_toolsets": "TALVAN_GUEST_TOOLSETS",
    "grants_path": "TALVAN_GRANTS_PATH",
    "session_source": "TALVAN_SESSION_SOURCE",
}

_INT_KEYS = ("wait_seconds", "heartbeat_seconds", "turn_timeout_seconds",
             "turn_idle_seconds", "turn_first_event_seconds", "max_steps_per_wake",
             "stop_grace_seconds", "update_check_seconds")
_BOOL_KEYS = ("personal_agent", "thread_continue", "tool_bridge")


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    api_base: str = DEFAULTS["api_base"]
    wait_seconds: int = 25
    heartbeat_seconds: int = 25
    turn_timeout_seconds: int = 3600
    turn_idle_seconds: int = 180
    turn_first_event_seconds: int = 600
    max_steps_per_wake: int = 12
    stop_grace_seconds: int = 20
    update_check_seconds: int = 5
    concurrency: int = 4
    model: str = ""
    provider: str = ""
    toolsets: str = ""
    cwd: str = ""
    lanes_dir: str = ""
    workspace_host: str = ""
    thread_continue: bool = False
    tool_bridge: bool = True
    personal_agent: bool = False
    owner_id: str = ""
    owner_names: str = ""
    owner_display_name: str = ""
    labels_db: str = ""
    release_mode: str = "refuse"
    draft_for: str = ""
    guest_toolsets: str = ""
    grants_path: str = ""
    session_source: str = "cli"
    source: str = "defaults"
    raw: Mapping[str, Any] = field(default_factory=dict)

    def normalised(self) -> "Settings":
        self.api_base = str(self.api_base or DEFAULTS["api_base"]).rstrip("/")
        self.wait_seconds = max(1, min(25, int(self.wait_seconds or 25)))
        self.heartbeat_seconds = max(5, int(self.heartbeat_seconds or 25))
        self.turn_timeout_seconds = max(30, int(self.turn_timeout_seconds or 3600))
        self.turn_idle_seconds = max(10, int(self.turn_idle_seconds or 180))
        self.turn_first_event_seconds = max(30, int(self.turn_first_event_seconds or 600))
        self.max_steps_per_wake = max(1, int(self.max_steps_per_wake or 12))
        # launchd's ExitTimeOut is 30 s. The loop drains for the grace and then joins the run
        # threads for 5 s more, so a grace above 20 would promise a wait nobody keeps and the
        # seat would be killed before the run is ended (ENG-105).
        grace = 20 if self.stop_grace_seconds is None else int(self.stop_grace_seconds)
        self.stop_grace_seconds = max(0, min(20, grace))
        self.update_check_seconds = max(1, int(self.update_check_seconds or 5))
        self.concurrency = max(1, min(32, int(self.concurrency or 4)))
        self.model = str(self.model or "").strip()
        self.provider = str(self.provider or "").strip()
        self.toolsets = str(self.toolsets or "").strip()
        self.cwd = str(self.cwd or "").strip()
        self.lanes_dir = str(self.lanes_dir or "").strip()
        self.workspace_host = str(self.workspace_host or "").strip()
        self.thread_continue = _as_bool(self.thread_continue)
        self.tool_bridge = _as_bool(self.tool_bridge)
        self.personal_agent = _as_bool(self.personal_agent)
        self.owner_id = str(self.owner_id or "").strip()
        self.owner_names = ", ".join(
            part.strip() for part in str(self.owner_names or "").split(",") if part.strip()
        )
        self.owner_display_name = str(self.owner_display_name or "").strip()
        self.labels_db = str(self.labels_db or "").strip()
        mode = str(self.release_mode or "refuse").strip().lower()
        self.release_mode = mode if mode in ("refuse", "draft") else "refuse"
        self.draft_for = ", ".join(p.strip() for p in str(self.draft_for or "").split(",") if p.strip())
        self.guest_toolsets = str(self.guest_toolsets or "").strip()
        self.grants_path = str(self.grants_path or "").strip()
        self.session_source = str(self.session_source or "cli").strip() or "cli"
        return self

    @property
    def owner_label(self) -> str:
        """How the owner is named to somebody else: a configured first name, else "the owner"."""
        return self.owner_display_name or "the owner"


def _config_path() -> Path:
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    profile = os.environ.get("HERMES_PROFILE")
    root = Path(home)
    if profile and profile not in ("default", ""):
        candidate = root / "profiles" / profile / "config.yaml"
        if candidate.is_file():
            return candidate
    return root / "config.yaml"


def _yaml_load(text: str) -> Any:
    """Parse YAML with whatever the host has: Hermes vendors ``hermes_yaml``; PyYAML may be absent.

    The plugin runs under Hermes's isolated interpreter, where ``import yaml`` fails, so asking the
    host's own loader (and, failing that, the host's already-merged config) is the only reliable way
    in. A silent ``{}`` here means every setting is ignored — including the personal-agent gate.
    """
    for name in ("hermes_yaml", "yaml"):
        try:
            module = __import__(name)
            return module.safe_load(text)
        except Exception:
            continue
    return None


def _read_settings_from_config() -> dict[str, Any]:
    """This plugin's settings, as Hermes resolved them (profile, managed scope, includes)."""
    try:  # the resolved config, exactly what `hermes plugins config` shows
        from hermes_cli.config import load_config_readonly  # type: ignore

        data = load_config_readonly()
    except Exception:
        data = None
    if not isinstance(data, Mapping):
        try:
            data = _yaml_load(_config_path().read_text(encoding="utf-8"))
        except OSError:
            return {}
    if not isinstance(data, Mapping):
        return {}
    entry = (((data.get("plugins") or {}).get("entries") or {}).get(PLUGIN_ID) or {})
    settings = entry.get("settings") if isinstance(entry, Mapping) else None
    return dict(settings) if isinstance(settings, Mapping) else {}


def load_settings() -> Settings:
    values = dict(DEFAULTS)
    source = ["defaults"]
    configured = _read_settings_from_config()
    if configured:
        values.update({k: v for k, v in configured.items() if k in DEFAULTS})
        source.append("config.yaml")
    for key, env_name in ENV_OVERRIDES.items():
        raw = os.environ.get(env_name)
        if raw is None or raw == "":
            continue
        if key in _INT_KEYS:
            try:
                values[key] = int(raw)
            except ValueError:
                continue
        elif key in _BOOL_KEYS:
            values[key] = _as_bool(raw)
        else:
            values[key] = raw
        source.append(env_name)
    return Settings(**{k: values[k] for k in DEFAULTS}, source="+".join(source), raw=values).normalised()
