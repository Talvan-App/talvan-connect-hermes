"""Where the tvr_ token lives.

Hermes' secret store is the profile's ``.env`` (mode 0600, loaded into the
process environment at startup; ``config_schema`` secrets are written there by
``hermes plugins config`` and the Desktop). This module reads that store and,
on macOS, falls back to the login Keychain -- the same place Talvan's own desktop
app keeps a seat token -- so a token never has to sit in a shell history, an
argv, or a log line.

Resolution order, first hit wins:
  1. TALVAN_RUNTIME_TOKEN in the environment (Hermes hydrates it from .env)
  2. TALVAN_RUNTIME_TOKEN=... in the active profile's .env (or <HERMES_HOME>/.env)
  3. macOS Keychain item, service "talvan-linked-seat", account "runtime-token"
  4. <plugin data>/token (0600) -- written only when 2 and 3 are unavailable
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

ENV_NAME = "TALVAN_RUNTIME_TOKEN"
KEYCHAIN_SERVICE = "talvan-linked-seat"
KEYCHAIN_ACCOUNT = "runtime-token"

_LINE = re.compile(r"^\s*(?:export\s+)?TALVAN_RUNTIME_TOKEN\s*=\s*(.*?)\s*$")


class TokenError(RuntimeError):
    pass


def hermes_home() -> Path:
    # A turn's plugin tool runs in the gateway process, whose HERMES_HOME is the default
    # ~/.hermes while the Hermes scope names the seat's profile (patch, ...). Ask Hermes for
    # the active profile home first, so a profile .env is found beside the profile's
    # plugin-data instead of the default .env, which has no token (ENG-293).
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        home = get_hermes_home()
        if home:
            return Path(home)
    except Exception:
        pass
    return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def env_path() -> Path:
    return hermes_home() / ".env"


def env_candidates() -> list[Path]:
    """Every .env this profile could be using, most specific first.

    A launchd job starts with a clean environment: HERMES_HOME, PATH, and nothing
    else. The token is therefore read from the file, not from the process env, and
    the file has to be found without help from the shell that stored it.
    """
    home = hermes_home()
    profile = (os.environ.get("HERMES_PROFILE") or os.environ.get("HERMES_SESSION_PROFILE") or "").strip()
    candidates: list[Path] = []
    in_profile_home = home.parent.name == "profiles" and bool(profile) and home.name == profile
    if profile and profile not in ("default",) and not in_profile_home:
        candidates.append(home / "profiles" / profile / ".env")
    candidates.append(home / ".env")
    root = Path.home() / ".hermes"
    # A profile home lives inside the real one; a home somewhere else (a temp dir, a
    # container) must not reach into the user's real .env.
    inside_real_home = home == root or root in home.parents
    if inside_real_home and root != home:
        candidates.append(root / ".env")
        candidates.append(root / "profiles" / "default" / ".env")
    seen: set[str] = set()
    out: list[Path] = []
    for path in candidates:
        key = str(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def _clean(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return value.strip()


def _from_env_file() -> Optional[tuple[str, str]]:
    for path in env_candidates():
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            m = _LINE.match(line)
            if m:
                value = _clean(m.group(1))
                if value:
                    return value, str(path)
    return None


def _from_keychain() -> Optional[str]:
    if not os.uname().sysname == "Darwin":
        return None
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return _clean(out.stdout) or None


def _from_data_file(data_dir: Optional[Path]) -> Optional[str]:
    if data_dir is None:
        return None
    try:
        return _clean((data_dir / "token").read_text(encoding="utf-8")) or None
    except OSError:
        return None


def read_token(data_dir: Optional[Path] = None) -> tuple[str, str]:
    """Return ``(token, where_it_came_from)``; raise TokenError when there is none.

    Order matters for a launchd job: its environment has no token (by design --
    the plist carries no secret), so the 0600 file is the normal source there.
    """
    value = _clean(os.environ.get(ENV_NAME, ""))
    found = _from_env_file()
    if value:
        # Hermes hydrates the profile .env into its own environment at startup, so a
        # launchd job sees the token without the plist carrying one. Say which file it
        # came from when the two agree, instead of calling it "environment" and leaving
        # the question open.
        if found and found[0] == value:
            return value, f"{found[1]} (loaded into the environment)"
        return value, "environment"
    if found:
        return found
    value = _from_keychain()
    if value:
        return value, f"keychain:{KEYCHAIN_SERVICE}"
    value = _from_data_file(data_dir)
    if value:
        return value, str(data_dir / "token")
    tried = ", ".join(str(p) for p in env_candidates())
    raise TokenError(
        "No Talvan runtime token. Link a seat in Talvan (Agent → Where it runs → Connect this Mac) "
        f"or paste one with `hermes talvan token`; it is stored as {ENV_NAME} in {env_path()} "
        f"(looked in: {tried})."
    )


def read_token_quiet(data_dir: Optional[Path] = None) -> Optional[str]:
    """The token, or None — for display and for install-time notes."""
    try:
        return read_token(data_dir)[0]
    except TokenError:
        return None


def write_env_token(token: str) -> Path:
    """Store the token in the profile's .env without disturbing the rest of the file.

    Written through a temp file in the same directory and an atomic replace, mode
    0600. The token is never logged and never placed in an argv.
    """
    token = token.strip()
    if not token:
        raise TokenError("Empty token.")
    if not token.startswith("tvr_"):
        raise TokenError("That doesn't look like a Talvan runtime token (they start with tvr_).")
    path = env_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    lines = text.splitlines()
    replaced = False
    for i, line in enumerate(lines):
        if _LINE.match(line):
            lines[i] = f"{ENV_NAME}={token}"
            replaced = True
            break
    if not replaced:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(f"{ENV_NAME}={token}")
    fd, tmp = tempfile.mkstemp(prefix=".env.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines).rstrip("\n") + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    os.environ[ENV_NAME] = token
    return path


def store_keychain(token: str) -> None:
    """Put the token in the login Keychain (used when .env is not writable)."""
    subprocess.run(
        ["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT,
         "-w", token],
        check=True, capture_output=True, text=True, timeout=10,
    )


def redact(token: str) -> str:
    if not token:
        return ""
    return f"{token[:4]}…{token[-4:]}" if len(token) > 12 else "tvr_…"
