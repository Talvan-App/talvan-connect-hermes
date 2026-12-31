"""Keep this machine's disk from filling with what the seat itself leaves behind (ENG-287).

Two things pile up on a machine that runs a seat every day:

- **Throwaway homes.** Tests and manual probes make a temporary ``HERMES_HOME`` under the
  system temp folder (``talvan-connect-*``, ``talvan-setup-*``, ``talvan-tpl-probe*``). A
  throwaway home that never got removed keeps an isolated Hermes runtime inside it (hundreds
  of megabytes each), and a week of them fills the disk. The seat sweeps the ones left by an
  older run when it starts and before a turn, and says how much it freed.
- **Lane build caches.** A coding lane keeps a cargo build folder outside the repo; one that
  no run has touched for a long time is rebuilt on demand, so an idle one is freed.

Nothing here touches a file a live run owns: a throwaway home is only removed when it is
older than ``THROWAWAY_MIN_AGE_MINUTES``, and a lane cache only when no file in it has been
written for ``LANE_CACHE_IDLE_HOURS`` and no process holds a file inside it.
"""

from __future__ import annotations

import errno
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

# A throwaway home is left for this long so a run that is still setting up, or a test that
# is still finishing, is never pulled out from under the process that owns it.
THROWAWAY_MIN_AGE_MINUTES = 30.0
# A lane build cache untouched for this long costs only a recompile to get back.
LANE_CACHE_IDLE_HOURS = 72.0
# What a free-disk check needs to breathe; under this the seat sweeps before a turn.
DISK_LOW_GB = 20.0
# Under this a write failing is far more likely the disk than anything else.
CRAMPED_GB = 0.25

# The temp folders a throwaway home is made under. The macOS per-user temp directory is
# where both the tests and the CLI put theirs; /tmp covers Linux and a manual `mktemp -d`.
_THROWAWAY_PREFIXES = ("talvan-connect-", "talvan-setup-", "talvan-tpl-probe")
_FULL_PHRASES = ("no space left on device", "enospc", "out of diskspace", "out of disk space",
                 "disk full")


@dataclass
class Sweep:
    """What one sweep removed, and how much space it gave back."""

    paths: list[str] = field(default_factory=list)
    freed_bytes: int = 0
    kept: list[str] = field(default_factory=list)
    homes: int = 0
    caches: int = 0

    @property
    def freed_gb(self) -> float:
        return round(self.freed_bytes / (1024.0 ** 3), 2)

    def line(self) -> str:
        """One sentence for a person: what was freed, or why nothing was."""
        if not self.paths:
            return "Nothing to free: no leftover throwaway folder or idle lane cache."
        parts = []
        if self.homes:
            parts.append(f"{self.homes} throwaway folder" + ("" if self.homes == 1 else "s"))
        if self.caches:
            parts.append(f"{self.caches} idle lane cache" + ("" if self.caches == 1 else "s"))
        return f"Freed {self.freed_gb:.2f} GB: removed {' and '.join(parts) or 'old files'}."


def free_gb(path: str | Path) -> Optional[float]:
    """Whole gigabytes free on the volume holding *path*; None when it cannot be read."""
    target = Path(path)
    while not target.exists() and target != target.parent:
        target = target.parent
    try:
        usage = os.statvfs(str(target))
    except OSError:
        return None
    return usage.f_bavail * usage.f_frsize / (1024.0 ** 3)


def temp_free_gb() -> Optional[float]:
    """Free gigabytes on the machine's temp volume, for the note a turn reads."""
    return free_gb(os.environ.get("TMPDIR") or tempfile.gettempdir())


def _dir_bytes(path: Path) -> int:
    """Bytes a directory tree holds. Walks without following links; never raises."""
    total = 0
    try:
        for root, dirs, files in os.walk(path, followlinks=False):
            for name in files:
                try:
                    total += os.lstat(os.path.join(root, name)).st_size
                except OSError:
                    pass
            # A symlinked directory is not descended; its own entry still counts.
            for name in list(dirs):
                p = os.path.join(root, name)
                if os.path.islink(p):
                    dirs.remove(name)
                    try:
                        total += os.lstat(p).st_size
                    except OSError:
                        pass
    except OSError:
        pass
    return total


def _is_busy(path: Path) -> bool:
    """True when a live process holds a file in *path* (a detached writer still finishing)."""
    try:
        out = subprocess.run(["lsof", "+D", str(path)], capture_output=True, text=True,
                             timeout=15)
        return out.returncode == 0 and bool(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return True  # Cannot tell: leave it alone rather than pull it from under a writer.


def _remove_tree(path: Path) -> bool:
    """Remove a directory tree, retrying while a detached writer is still finishing it."""
    if not path.exists():
        return True
    deadline = time.monotonic() + 30.0
    delay = 0.1
    while True:
        try:
            shutil.rmtree(path, ignore_errors=False)
        except OSError:
            pass
        if not path.exists():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(delay)
        delay = min(1.0, delay * 2)


def _temp_dirs() -> list[Path]:
    """Where a throwaway home may be: TMPDIR, /tmp and /private/tmp (same place on macOS)."""
    candidates = [Path(os.environ.get("TMPDIR") or tempfile.gettempdir()), Path("/tmp"),
                  Path("/private/tmp")]
    out: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        key = str(p.resolve()) if p.exists() else str(p)
        if key not in seen and p.is_dir():
            seen.add(key)
            out.append(p)
    return out


def leftover_homes(*, now: Optional[float] = None,
                   min_age_minutes: float = THROWAWAY_MIN_AGE_MINUTES,
                   roots: Optional[Iterable[Path]] = None) -> list[Path]:
    """Throwaway homes an older run left behind, oldest first.

    A home is a directory whose name starts with one of the throwaway prefixes and whose
    folder was last touched before *min_age_minutes* ago. Anything a live process still
    holds open is skipped: it belongs to a run that is still using it.
    """
    now = time.time() if now is None else now
    cutoff = now - max(0.0, float(min_age_minutes)) * 60.0
    found: list[Path] = []
    for root in (roots if roots is not None else _temp_dirs()):
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if not any(name.startswith(prefix) for prefix in _THROWAWAY_PREFIXES):
                continue
            if not entry.is_dir() or entry.is_symlink():
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            if st.st_mtime > cutoff:
                continue
            found.append(entry)
    found.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0)
    return found


def lane_cache_dirs(cache_root: Optional[str] = None) -> list[Path]:
    """Every lane build cache folder under the user cache (``.../Caches/talvan/lanes``)."""
    if not cache_root:
        base = Path.home() / "Library" / "Caches" / "talvan" if sys.platform == "darwin" \
            else Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "talvan"
        cache_root = str(base / "lanes")
    root = Path(os.path.expanduser(str(cache_root or "").strip()))
    if not root.is_dir():
        return []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []  # an unreadable cache root is never worth failing a sweep over
    return [entry for entry in entries if entry.is_dir() and not entry.is_symlink()]


def _cache_idle(path: Path, hours: float, now: float) -> bool:
    """True when nothing under *path* has been written in *hours* hours."""
    cutoff = now - max(0.0, float(hours)) * 3600.0
    try:
        for root, dirs, files in os.walk(path):
            for name in files + dirs:
                try:
                    if os.lstat(os.path.join(root, name)).st_mtime > cutoff:
                        return False  # a recent write: stop looking, this cache is in use
                except OSError:
                    continue
    except OSError:
        return False
    return True


def sweep(*, now: Optional[float] = None, min_age_minutes: float = THROWAWAY_MIN_AGE_MINUTES,
          cache_root: Optional[str] = None, idle_hours: float = LANE_CACHE_IDLE_HOURS,
          dry_run: bool = False, roots: Optional[Iterable[Path]] = None) -> Sweep:
    """Free the leftovers: old throwaway homes, and lane build caches no run has touched."""
    now = time.time() if now is None else now
    result = Sweep()
    for home in leftover_homes(now=now, min_age_minutes=min_age_minutes, roots=roots):
        if _is_busy(home):
            result.kept.append(str(home))
            continue
        size = _dir_bytes(home)
        if dry_run or _remove_tree(home):
            result.paths.append(str(home))
            result.freed_bytes += size
            result.homes += 1
        else:
            result.kept.append(str(home))
    for cache in lane_cache_dirs(cache_root):
        if not _cache_idle(cache, idle_hours, now) or _is_busy(cache):
            result.kept.append(str(cache))
            continue
        size = _dir_bytes(cache)
        if dry_run or _remove_tree(cache):
            result.paths.append(str(cache))
            result.freed_bytes += size
            result.caches += 1
        else:
            result.kept.append(str(cache))
    return result


def looks_full(value: "BaseException | str | None") -> bool:
    """True when *value* says the disk refused a write (ENOSPC), not some other failure."""
    if isinstance(value, BaseException) and getattr(value, "errno", None) == errno.ENOSPC:
        return True
    text = str(value if value is not None else "").lower()
    return any(phrase in text for phrase in _FULL_PHRASES)


def cramped() -> bool:
    """True when the temp volume is so close to full a write failing is likely the disk."""
    free = temp_free_gb()
    return free is not None and free < CRAMPED_GB


def disk_error_text(free: Optional[float] = None, tmp: Optional[str] = None) -> str:
    """What a person reads when a turn could not start: the cause and the command that fixes it."""
    if free is None:
        free = free_gb(tmp) if tmp else temp_free_gb()
    held = ("free space could not be read" if free is None
            else f"there is {free:.1f} GB free on this machine")
    return (
        "The disk is full, so this turn could not start and nothing was written for this step. "
        f"Right now {held}. "
        "Run `hermes talvan clean` to remove throwaway folders and idle lane caches an older "
        "run left, or free space on the machine, then ask again."
    )
