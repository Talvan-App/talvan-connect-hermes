"""Run the seat on boot.

The seat must hold exactly one long-poll, so it is its own supervised process, not
a thread inside the gateway: a gateway restart then costs nothing, and the seat
survives Hermes updates. macOS launchd starts it at login and restarts a crash.

    hermes talvan install-boot     write the LaunchAgent, bootstrap it, verify it runs
    hermes talvan uninstall-boot   boot it out and remove the plist

The plist carries no secret. The job starts with HERMES_HOME, HERMES_PROFILE and
PATH only; the token is read from the profile's 0600 .env by the process itself.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import secrets

LABEL = "ai.hermes.talvan-seat"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _service() -> str:
    return f"{_domain()}/{LABEL}"


def service_name() -> str:
    """The launchd service, as `launchctl print` wants it."""
    return _service()


def program_argv() -> list[str]:
    try:
        from hermes_cli.chat_launch import hermes_command  # type: ignore

        return hermes_command(["talvan", "run"])
    except Exception:
        return ["hermes", "talvan", "run"]


def log_dir() -> Path:
    path = secrets.hermes_home() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def payload() -> dict[str, Any]:
    env = {
        "HERMES_HOME": str(secrets.hermes_home()),
        "PATH": os.environ.get("PATH") or "/usr/bin:/bin:/usr/sbin:/sbin",
    }
    profile = os.environ.get("HERMES_PROFILE")
    if profile:
        env["HERMES_PROFILE"] = profile
    return {
        "Label": LABEL,
        "ProgramArguments": program_argv(),
        "WorkingDirectory": str(secrets.hermes_home()),
        "EnvironmentVariables": env,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "ExitTimeOut": 30,
        "ProcessType": "Background",
        "StandardOutPath": str(log_dir() / "talvan-seat.out.log"),
        "StandardErrorPath": str(log_dir() / "talvan-seat.err.log"),
    }


def _launchctl(*args: str, timeout: float = 20) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(["launchctl", *args], 1, "", str(exc))


def _print_service() -> dict[str, Any]:
    out: dict[str, Any] = {"label": LABEL, "plist": str(PLIST), "installed": PLIST.exists(),
                           "loaded": False, "pid": None, "state": "not loaded",
                           "argv": program_argv(), "detail": ""}
    result = _launchctl("print", _service(), timeout=15)
    if result.returncode != 0:
        out["detail"] = (result.stderr or result.stdout or "").strip()
        return out
    out["loaded"] = True
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("state = "):
            out["state"] = stripped.split("=", 1)[1].strip()
        elif stripped.startswith("pid = "):
            try:
                out["pid"] = int(stripped.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif stripped.startswith("last exit code = "):
            out["detail"] = stripped
    return out


def status() -> dict[str, Any]:
    if sys.platform != "darwin":
        return {"label": LABEL, "plist": str(PLIST), "installed": False, "loaded": False,
                "pid": None, "state": "not supported", "argv": program_argv(),
                "detail": "install-boot is macOS (launchd) only; on Linux run "
                          "`hermes talvan run` under systemd or another supervisor"}
    return _print_service()


def wait_running(timeout: float = 20.0) -> dict[str, Any]:
    """Poll launchd until the job has a pid (RunAtLoad starts it at once).

    launchd reports a Background LaunchAgent as ``running`` once its process is up;
    some states read ``active`` with a pid, which means the same thing here.
    """
    deadline = time.time() + timeout
    state: dict[str, Any] = {}
    while time.time() < deadline:
        state = _print_service()
        if state["loaded"] and state["pid"] and state["state"] in ("running", "active"):
            return state
        time.sleep(0.5)
    return state


def install(timeout: float = 30.0, quiet: bool = False) -> dict[str, Any]:
    """Write the plist, (re)load the job, and wait until launchd says it is running.

    Returns the verified state. Raises RuntimeError with launchd's own words when
    the job is not running afterwards, so an installed-but-not-loaded agent can
    never be reported as done. macOS only: another init system needs its own unit.
    """
    if sys.platform != "darwin":
        raise RuntimeError(
            "install-boot writes a macOS LaunchAgent, so it only runs on macOS. "
            "On Linux, run `hermes talvan run` under systemd (Restart=always) and point "
            "your unit at the same profile.")
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    if not quiet and secrets.read_token_quiet() is None:
        # Not fatal: the supervisor parks and re-reads every 60 s. Say it plainly.
        print(f"note: no runtime token yet; the seat will wait for {secrets.env_path()}")
    with open(PLIST, "wb") as fh:
        plistlib.dump(payload(), fh)
    os.chmod(PLIST, 0o644)
    started = time.time()

    # Replace any earlier copy so a changed argv or env takes effect. A job that was
    # never loaded makes bootout fail with "No such process"; that is not an error.
    _launchctl("bootout", _service())
    last_error = ""
    deadline = time.time() + 15
    while time.time() < deadline:
        result = _launchctl("bootstrap", _domain(), str(PLIST))
        if result.returncode == 0:
            break
        last_error = (result.stderr or result.stdout or "").strip()
        if "already bootstrapped" in last_error or "already loaded" in last_error:
            break
        time.sleep(1.0)
    else:
        legacy = _launchctl("load", "-w", str(PLIST))
        if legacy.returncode != 0:
            raise RuntimeError(
                "launchd would not load the agent.\n"
                f"  bootstrap: {last_error or '(no output)'}\n"
                f"  load:      {(legacy.stderr or legacy.stdout).strip() or '(no output)'}\n"
                f"  plist:     {PLIST}"
            )

    state = wait_running(timeout=max(5.0, timeout - (time.time() - started)))
    if not state.get("loaded") or not state.get("pid") or state.get("state") not in ("running", "active"):
        raise RuntimeError(
            "the agent was written and loaded, but launchd does not report it running.\n"
            f"  state: {state.get('state')}  pid: {state.get('pid')}\n"
            f"  detail: {state.get('detail') or '(none)'}\n"
            + _stderr_tail()
        )
    return state


def _stderr_tail(lines: int = 8) -> str:
    try:
        tail = (log_dir() / "talvan-seat.err.log").read_text(
            encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return ""
    return "  stderr tail:\n" + "\n".join("    " + line for line in tail) if tail else ""


def kickstart() -> None:
    """Restart the job now."""
    result = _launchctl("kickstart", "-k", _service())
    if result.returncode != 0:
        _launchctl("bootout", _service())
        _launchctl("bootstrap", _domain(), str(PLIST))


def uninstall() -> bool:
    _launchctl("bootout", _service())
    _launchctl("unload", "-w", str(PLIST))
    existed = PLIST.exists()
    try:
        PLIST.unlink()
    except OSError:
        pass
    return existed


def tail(lines: int = 40) -> str:
    chunks: list[str] = []
    for name in ("talvan-seat.out.log", "talvan-seat.err.log"):
        path = log_dir() / name
        try:
            text = path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
        except OSError:
            continue
        if text:
            chunks.append(f"--- {name} ---\n" + "\n".join(text))
    return "\n".join(chunks) or "(no launchd log output yet)"
