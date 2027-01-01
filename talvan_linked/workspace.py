"""The coding seat's workspace: a lane, a branch, and the run's GitHub token.

A linked seat on a repository gets ``github`` in its run context (ENG-84): a repo, a narrow
installation token (contents: write, pull_requests: write, one hour, one PR per run) and this
seat's branch prefix. This module turns that into something a Hermes turn can actually use:

- **A lane.** One of the project's ready checkouts under ``lanes_dir`` (lane1, lane2, ...),
  claimed with a non-blocking flock so two runs never share a working tree.
- **A branch.** A new branch off the default branch (``<branch_prefix><issue>-<run tail>``), or
  the branch a resumed wake already owns (``wake.workspace.branch``). The working tree is reset
  only for a new branch, never for a resumed one.
- **The token.** Passed to the turn as ``TALVAN_GITHUB_TOKEN`` / ``GH_TOKEN`` / ``GITHUB_TOKEN``
  and through a small askpass script, so plain ``git push`` and ``gh pr create`` work without the
  token ever appearing in the prompt, in a command line, or in the transcript.

Nothing here posts to Talvan; the supervisor sends the returned workspace on heartbeats and end.
"""

from __future__ import annotations

import fcntl
import os
import re
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_ISSUE_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9})-(\d{1,6})\b")


class WorkspaceError(RuntimeError):
    """A lane or branch could not be prepared. ``blocker`` names the file git refused over."""

    def __init__(self, message: str, *, blocker: str = "", stderr: str = ""):
        super().__init__(message)
        self.blocker = blocker
        self.stderr = stderr


@dataclass
class Lane:
    name: str
    path: Path
    _fh: object = None

    def release(self) -> None:
        try:
            if self._fh is not None:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)  # type: ignore[union-attr]
                self._fh.close()  # type: ignore[union-attr]
        except OSError:
            pass
        finally:
            self._fh = None


class LanePool:
    """The ready checkouts in one directory, each claimable by one run at a time."""

    def __init__(self, lanes_dir: str):
        self.dir = Path(os.path.expanduser(str(lanes_dir or "").strip()))
        if not self.dir.is_dir():
            raise WorkspaceError(f"lanes_dir {self.dir} is not a directory")
        self.lanes = sorted(
            p for p in self.dir.iterdir()
            if p.is_dir() and p.name.startswith("lane") and (p / ".git").exists()
        )
        if not self.lanes:
            raise WorkspaceError(f"no lane1, lane2 ... checkouts under {self.dir}")

    def acquire(self, cancel=None, poll: float = 0.5,
                skip: Optional[set] = None) -> Optional[Lane]:
        """Claim the first free lane. Returns None if cancel was set while waiting, or when
        every lane is in ``skip`` (lanes that just would not reset, ENG-312)."""
        skipped = set(skip or ())
        waiting = [p for p in self.lanes if p.name not in skipped]
        if not waiting:
            return None
        while not (cancel is not None and cancel.is_set()):
            for path in waiting:
                lock_path = self.dir / f".{path.name}.lock"
                fh = open(lock_path, "a+")
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    fh.close()
                    continue
                try:
                    fh.seek(0)
                    fh.truncate()
                    fh.write(str(os.getpid()))
                    fh.flush()
                except OSError:
                    pass
                return Lane(path.name, path, fh)
            time.sleep(poll)
        return None


def seat_prefix(handle: str) -> str:
    """The branch prefix this seat may push to: ``seat/<handle>/`` (same slug as Talvan's)."""
    slug = "".join(c if (c.isalnum() or c == "-") else "-" for c in str(handle or "").strip().lower())
    slug = slug.strip("-") or "agent"
    return f"seat/{slug}/"


def issue_ref(task: str = "", title: str = "") -> str:
    """The issue key for a branch name: ``eng-193``, or empty."""
    for text in (task, title):
        m = _ISSUE_RE.search(text or "")
        if m:
            return f"{m.group(1).lower()}-{m.group(2)}"
    return ""


def branch_name(prefix: str, run: str, task: str = "", title: str = "") -> str:
    """A branch under the seat's prefix that one run owns: ``seat/patch/eng-193-a1b2c3d4``."""
    tail = re.sub(r"[^a-z0-9]+", "", str(run or "").lower())[-8:] or "run"
    ref = issue_ref(task, title)
    name = f"{ref}-{tail}" if ref else f"run-{tail}"
    pre = str(prefix or "").strip()
    if pre and not pre.endswith("/"):
        pre += "/"
    return f"{pre}{name}"


def _askpass(lanes_dir: Path) -> Path:
    """The helper git calls for the token; it reads it from the turn's environment."""
    path = lanes_dir / ".talvan-askpass.sh"
    body = (
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  Username*) echo x-access-token ;;\n"
        '  *) echo "$TALVAN_GITHUB_TOKEN" ;;\n'
        "esac\n"
    )
    if not path.exists() or path.read_text(encoding="utf-8") != body:
        path.write_text(body, encoding="utf-8")
        os.chmod(path, 0o700)
    return path


def git_env(github: dict, lanes_dir: Path) -> dict:
    """The environment git and gh need.

    With a run token: the token (for gh) and our askpass (for git). Without one (a coding run
    whose repository had no GitHub access): leave gh/git to whatever credentials this machine
    already has — an askpass reading an empty token would break a working git credential helper.
    """
    env = dict(os.environ)
    token = str((github or {}).get("token") or "").strip()
    if token:
        env["TALVAN_GITHUB_TOKEN"] = token
        env["GH_TOKEN"] = token
        env["GITHUB_TOKEN"] = token
        env["GIT_ASKPASS"] = str(_askpass(lanes_dir))
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


_LOCK_RE = re.compile(r"Unable to create '([^']+\.lock)'")
_UNTRACKED_RE = re.compile(r"untracked working tree files would be overwritten by checkout:\s*\n\t([^\n]+)")


def no_lane_reason(failures: list[dict]) -> str:
    """The sentence a run ends with when no lane could be reset (ENG-312).

    One line in plain words that leads with the blocking file, because Talvan's `Not started:`
    line on the issue keeps only the first 160 characters. Talvan keeps the whole sentence on
    the run.
    """
    rows = [f for f in (failures or []) if isinstance(f, dict)]
    named = [f for f in rows if str(f.get("blocker") or "").strip()]
    if named:
        first = named[0]
        lane = str(first.get("lane") or "").strip()
        blocker = str(first.get("blocker") or "").strip()
        others = len(rows) - 1
        rest = ""
        if others == 1:
            rest = " and one more lane"
        elif others > 1:
            rest = f" and {others} more lanes"
        where = f"blocks {lane}{rest}" if lane else f"blocks a lane{rest}"
        sentence = f"No lane could be reset: {blocker} {where}. Nothing ran."
        return sentence[:400]
    errs = [str(f.get("error") or "").strip() for f in rows if str(f.get("error") or "").strip()]
    detail = errs[0][:200] if errs else "no lane was free"
    return f"No lane could be reset: {detail}. Nothing ran."[:400]


def blocked_path(stderr: str, lane: str) -> str:
    """The file git refused over, or empty when its message names none (ENG-312).

    The one git failure that keeps coming back is a lock file left by a crashed process:
    ``fatal: Unable to create '<lane>/.git/index.lock': File exists.`` Its last line is
    ``remove the file manually to continue.`` and names nothing, so the path is read out of the
    ``Unable to create`` line, or the checkout refusal that lists the files in the way.
    """
    text = str(stderr or "")
    m = _LOCK_RE.search(text)
    if m:
        raw = m.group(1).strip()
        return raw if os.path.isabs(raw) else str(Path(lane) / raw)
    m = _UNTRACKED_RE.search(text)
    if m:
        raw = m.group(1).strip()
        return raw if os.path.isabs(raw) else str(Path(lane) / raw)
    return ""


def _git(lane: Path, args: list[str], env: dict, timeout: int =180) -> str:
    proc = subprocess.run(["git", "-C", str(lane), *args], capture_output=True, text=True,
                          env=env, timeout=timeout)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip().splitlines()
        last = err[-1] if err else str(proc.returncode)
        blocker = blocked_path(proc.stderr or proc.stdout or "", str(lane))
        msg = f"git {' '.join(args[:2])} failed: {last}"
        if blocker:
            msg = f"git {' '.join(args[:2])} failed: {last} ({blocker})"
        raise WorkspaceError(msg, blocker=blocker, stderr=proc.stderr or proc.stdout or "")
    return (proc.stdout or "").strip()


def _default_remote(lane: Path, env: dict) -> str:
    try:
        head = _git(lane, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], env)
        if head:
            return head
    except WorkspaceError:
        pass
    for cand in ("origin/main", "origin/master"):
        try:
            _git(lane, ["rev-parse", "--verify", "--quiet", cand], env)
            return cand
        except WorkspaceError:
            continue
    raise WorkspaceError("no origin/main or origin/master to branch from")


def prepare(lane_path: Path, github: dict, *, resume: bool = False,
            prev_workspace: Optional[dict] = None, run: str = "",
            task: str = "", title: str = "", settings=None) -> dict:
    """Fetch, choose the branch, and leave the lane ready. Returns the workspace record."""
    lanes_dir = lane_path.parent
    env = git_env(github, lanes_dir)
    try:
        _git(lane_path, ["fetch", "origin", "--prune", "--quiet"], env)
    except WorkspaceError:
        # With a run token a failed fetch is a real failure. Without one, the lane may simply
        # have no credentials; branch from the origin/main it already has if it has one.
        if str(github.get("token") or "").strip():
            raise
    prefix = str(github.get("branch_prefix") or "")
    prev_branch = str((prev_workspace or {}).get("branch") or "").strip()
    branch = ""
    if resume and prev_branch:
        # The wake owns this branch: keep its commits and any uncommitted work in the lane.
        try:
            try:
                _git(lane_path, ["fetch", "origin", prev_branch, "--quiet"], env)
            except WorkspaceError:
                pass
            _git(lane_path, ["checkout", "-B", prev_branch, f"origin/{prev_branch}"], env)
            branch = prev_branch
        except WorkspaceError:
            try:
                _git(lane_path, ["checkout", "-B", prev_branch], env)
                branch = prev_branch
            except WorkspaceError:
                branch = ""
    if not branch:
        default = _default_remote(lane_path, env)
        branch = branch_name(prefix, run, task, title)
        # A fresh branch starts clean; a lane may hold the last run's uncommitted work.
        _git(lane_path, ["reset", "--hard", "--quiet"], env)
        _git(lane_path, ["clean", "-fdq"], env)
        _git(lane_path, ["checkout", "-B", branch, default], env)
    host = str(getattr(settings, "workspace_host", "") or "").strip() or socket.gethostname()
    return {"host": host, "branch": branch, "worktree": str(lane_path)}


def turn_env(github: dict, ws: dict, lane_path: Path) -> dict:
    """What the Hermes turn's process gets beyond os.environ: the token and where it works."""
    env = git_env(github, lane_path.parent)
    extra = {
        "TALVAN_WORKSPACE_BRANCH": str(ws.get("branch") or ""),
        "TALVAN_WORKSPACE_DIR": str(lane_path),
        "TALVAN_GITHUB_REPO": str(github.get("repo") or ""),
        "TALVAN_GITHUB_REMOTE": str(github.get("remote") or ""),
        "TALVAN_BRANCH_PREFIX": str(github.get("branch_prefix") or ""),
        "GIT_TERMINAL_PROMPT": "0",
    }
    if ws.get("no_github"):
        extra["TALVAN_WORKSPACE_NO_GITHUB"] = "1"
    if env.get("GIT_ASKPASS"):
        extra["GIT_ASKPASS"] = str(env["GIT_ASKPASS"])
    for key in ("TALVAN_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        if env.get(key):
            extra[key] = env[key]
    return extra


_PR_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+")


def find_pr_url(text: str) -> str:
    """The first pull request URL a step's message names, or empty."""
    m = _PR_RE.search(text or "")
    return m.group(0) if m else ""
