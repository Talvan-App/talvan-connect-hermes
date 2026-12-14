"""An update to the seat's own code, noticed while the seat is working.

Nothing here updates anything. A person, a package manager or another agent replaces the
files under the plugin root; this plugin has no self-updater and never asks a network for
one. What the seat *can* control is when it starts running the new files.

Python keeps the modules it already imported, so a run in flight keeps the code it claimed
on and is never handed a half-swapped tree from inside this process. The cost is that the
swap does nothing at all until the supervisor restarts — and until ENG-105 nothing restarted
it, so an update mid-ask left the seat down with runs queued.

So: watch the tree this module was loaded from, record a change as pending, and report it
only when nothing is in flight.

    fingerprint()   what the tree on disk is now, cheap enough to take every few seconds
    UpdateWatcher   a thread: poll it, mark a change pending, wait for a free seat, then
                    call ``on_ready`` once
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

# The plugin root: talvan_linked/ is one level under it.
ROOT = Path(__file__).resolve().parent.parent

# Only files a restart would change behaviour on. A log, a __pycache__ entry or an editor's
# swap file must never read as "the code changed".
SUFFIXES = (".py", ".yaml", ".yml", ".toml")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def plugin_version(root: Optional[Path] = None) -> str:
    """The version ``plugin.yaml`` names, read as text so this needs no YAML dependency."""
    try:
        text = (Path(root or ROOT) / "plugin.yaml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    found = re.search(r"^version:\s*[\"']?([^\"'\s]+)", text, re.MULTILINE)
    return found.group(1) if found else ""


def fingerprint(root: Optional[Path] = None) -> str:
    """A short hash of the plugin tree as it is on disk.

    File contents, not mtimes: a `touch`, a reinstall that rewrites identical files, or an
    editor saving without a change must not read as "the code changed" — each of those would
    restart a working seat for nothing. The tree is small enough to hash every few seconds.
    """
    base = Path(root or ROOT)
    digest = hashlib.sha256()
    try:
        paths = sorted(base.rglob("*"))
    except OSError:
        return ""
    for path in paths:
        if path.suffix not in SUFFIXES or not path.is_file():
            continue
        if ".git" in path.parts or "__pycache__" in path.parts:
            continue
        try:
            digest.update(str(path.relative_to(base)).encode("utf-8", "replace"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\n")
        except OSError:
            continue
    return digest.hexdigest()[:16]


def check_seconds(default: float = 5.0) -> float:
    try:
        return max(1.0, float(os.environ.get("TALVAN_UPDATE_CHECK_SECONDS") or default))
    except (TypeError, ValueError):
        return default


class UpdateWatcher(threading.Thread):
    """Watches the plugin tree and reports a change once the seat is free.

    ``is_free`` answers "no run is in flight". The watcher never reports a change while a run
    is being driven — that is the whole point — and it reports each change once, even when the
    tree moves again while it waits (the row keeps the newest fingerprint and version).
    """

    def __init__(self, *, is_free: Callable[[], bool],
                 on_ready: Callable[[dict], None],
                 claim: Optional[Callable[[dict], bool]] = None,
                 on_pending: Optional[Callable[[dict], None]] = None,
                 on_cleared: Optional[Callable[[], None]] = None,
                 baseline: Optional[str] = None,
                 interval: Optional[float] = None,
                 root: Optional[Path] = None) -> None:
        super().__init__(name="talvan-update-watch", daemon=True)
        self.is_free = is_free
        self.on_ready = on_ready
        # `is_free` is a look, not a promise: a wake can be claimed between it and the
        # restart. `claim` is the seat's own decision, taken under its lock: it returns True
        # only if it has committed to restarting, and False if a run appeared or the seat is
        # stopping — in which case the change stays pending and the next look tries again
        # (ENG-105).
        self.claim = claim
        self.on_pending = on_pending
        self.on_cleared = on_cleared
        self.root = Path(root or ROOT)
        self.baseline = baseline if baseline is not None else fingerprint(self.root)
        self.version = plugin_version(self.root)
        self.interval = float(interval if interval is not None else check_seconds())
        self.pending: Optional[dict] = None
        self.stop_event = threading.Event()

    def check(self) -> Optional[dict]:
        """One look. Returns the row when a pending change has just been reported as ready."""
        now = fingerprint(self.root)
        if now and now != self.baseline:
            if self.pending is None or self.pending.get("to_fingerprint") != now:
                row = self.pending or {
                    "from_fingerprint": self.baseline,
                    "from_version": self.version,
                    "at": now_iso(),
                }
                row.update(to_fingerprint=now, to_version=plugin_version(self.root))
                self.pending = row
                if self.on_pending is not None:
                    try:
                        self.on_pending(dict(row))
                    except Exception:  # noqa: BLE001 - a watcher must never take the seat down
                        pass
            if not self.is_free():
                return None
            row = dict(self.pending or {})
            if self.claim is not None and not self.claim(dict(row)):
                # The seat took a run, or began stopping, after the look above. Nothing may
                # be taken from it, and nothing may be forgotten: keep the change pending.
                return None
            self.baseline = now
            self.version = row.get("to_version") or self.version
            self.pending = None
            self.on_ready(row)
            return row
        if self.pending is not None:
            # The tree came back to what is loaded (a revert, a swap that was undone): there is
            # nothing to restart onto, and nothing may keep saying there is — whether or not a
            # run is in flight.
            self.pending = None
            if self.on_cleared is not None:
                try:
                    self.on_cleared()
                except Exception:  # noqa: BLE001
                    pass
        return None

    def run(self) -> None:
        while not self.stop_event.wait(self.interval):
            try:
                self.check()
            except Exception:  # noqa: BLE001
                continue

    def stop(self) -> None:
        self.stop_event.set()
