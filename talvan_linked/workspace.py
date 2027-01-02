"""The coding seat's workspace: a lane, a branch, and the run's GitHub token.

A linked seat on a repository gets ``github`` in its run context (ENG-84): a repo, a narrow
installation token (contents: write, pull_requests: write, one hour, one PR per run) and this
seat's branch prefix. This module turns that into something a Hermes turn can actually use:

- **A lane.** One of the project's ready checkouts under ``lanes_dir`` (lane1, lane2, ...),
  claimed with a non-blocking flock so two runs never share a working tree.
- **A branch.** A new branch off the default branch (``<branch_prefix><issue>-<run tail>``), or
  the branch a resumed wake already owns (``wake.workspace.branch``). The working tree is reset
  only for a new branch, never for a resumed one.
- **A rescue.** A resumed lane that holds commits only on this machine gets them pushed to
  ``wip/<branch>-rescue-<UTC date>-<run tail>`` before the branch is reset to the remote
  (ENG-117). Every rescue gets its own name and never overwrites one origin already holds, so
  a second rescue of the same branch on the same day survives too. When the push fails the lane
  is left untouched and :class:`RescueError` stops the run.
- **The token.** Passed to the turn as ``TALVAN_GITHUB_TOKEN`` / ``GH_TOKEN`` / ``GITHUB_TOKEN``
  and through a small askpass script, so plain ``git push`` and ``gh pr create`` work without the
  token ever appearing in the prompt, in a command line, or in the transcript. Hermes loads the
  profile's ``.env`` over that environment, so a GitHub token line there would replace the run's
  own; such a run is refused before it starts (ENG-228, ``guard_run_token``).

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


class RescueError(WorkspaceError):
    """A resumed lane holds local commits that could not be saved to a rescue branch.

    Nothing was touched: the lane still holds its commits, so the run stops here and the
    issue is told why (ENG-117).
    """

    def __init__(self, message: str, *, commits: int = 0, branch: str = "", target: str = ""):
        super().__init__(message)
        self.commits = commits
        self.branch = branch
        self.target = target


class TokenShadowed(WorkspaceError):
    """The profile's ``.env`` sets a GitHub token, which Hermes loads over the run's own (ENG-228).

    A ``WorkspaceError`` the caller must not run on from: the turn must not start, or its pull
    requests would be opened as the person. The supervisor ends the run with this message.
    """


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


def utc_date(when: Optional[float] = None) -> str:
    """The UTC date written into a rescue branch name: ``2026-12-28``."""
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() if when is None else when))


def rescue_branch(branch: str, when: Optional[float] = None, run: str = "",
                  attempt: int = 0) -> str:
    """Where a resumed lane's local-only commits are saved before it is reset (ENG-117).

    ``wip/<branch>-rescue-<UTC date>-<run tail>``: the tail of the run doing the rescue, so two
    rescues of one branch on one day never meet on one name (the second push would be refused
    as non-fast-forward, and every retry would fail the same way until the date rolled over).
    ``attempt`` > 0 adds ``-2``, ``-3``... when even that name is already taken on origin.
    """
    tail = re.sub(r"[^a-z0-9]+", "", str(run or "").lower())[-8:]
    name = f"wip/{branch}-rescue-{utc_date(when)}"
    if tail:
        name += f"-{tail}"
    if attempt > 0:
        name += f"-{attempt + 1}"
    return name


def issue_identifier(task: str = "", title: str = "") -> str:
    """The issue key as Tracker writes it: ``ENG-117``, or empty."""
    for text in (task, title):
        m = _ISSUE_RE.search(text or "")
        if m:
            return m.group(0)
    return ""


def rescue_note(rescue: dict, issue: str = "", branch: str = "") -> Optional[dict]:
    """The one-line note on the issue after a resume had to save local commits (ENG-117).

    A tracker comment call for the run's step. The prose is one plain sentence pair with no
    identifiers; branch names and the rest belong in ``details`` (Talvan's own note rule).
    Returns None when the session names no issue.
    """
    if not issue:
        return None
    n = int(rescue.get("commits") or 0)
    saved = str(rescue.get("branch") or "")
    if rescue.get("failed"):
        summary = ("Could not resume the saved work: the local commits could not be saved to a "
                   "rescue branch. The worktree was left as it is and nothing has run.")
        details = "\n".join(filter(None, [
            f"branch: {branch}",
            f"local commits not on origin: {n}",
            f"rescue branch tried: {saved}",
            f"push error: {str(rescue.get('error') or '')[:300]}",
            "The worktree is untouched; the run stopped here.",
        ]))
        why = "Say on the issue that local commits could not be saved and the run stopped"
    else:
        if n == 1:
            summary = ("Could not resume the saved work: 1 local commit was not on the remote "
                       "branch. It was saved to a rescue branch, and this run starts again from "
                       "the branch.")
        else:
            summary = (f"Could not resume the saved work: {n} local commits were not on the "
                       "remote branch. They were saved to a rescue branch, and this run starts "
                       "again from the branch.")
        details = "\n".join(filter(None, [
            f"branch: {branch}",
            f"local commits not on origin: {n}",
            f"saved to: {saved} (git push origin HEAD:refs/heads/{saved})",
            f"the lane was reset to origin/{branch} and the run carried on",
        ]))
        why = ("Say on the issue that local commits were saved to a rescue branch and "
               "the run carried on")
    return {"name": "tracker_comment_issue",
            "input": {"issue": issue, "summary": summary, "details": details},
            "why": why[:200]}


def _local_only_commits(lane: Path, branch: str, env: dict) -> int:
    """Commits on the lane's HEAD that origin does not have for this branch."""
    remote_ref = f"origin/{branch}"
    try:
        _git(lane, ["rev-parse", "--verify", "--quiet", remote_ref], env)
    except WorkspaceError:
        # The branch was never pushed: whatever no remote holds is local-only.
        return int(_git(lane, ["rev-list", "--count", "HEAD", "--not", "--remotes"], env) or "0")
    return int(_git(lane, ["rev-list", "--count", f"{remote_ref}..HEAD"], env) or "0")


def _remote_head(lane: Path, ref: str, env: dict) -> str:
    """The commit origin holds for ``ref``, or empty when it has no such ref or cannot be asked."""
    try:
        out = _git(lane, ["ls-remote", "--heads", "origin", f"refs/heads/{ref}"], env)
    except WorkspaceError:
        return ""
    parts = out.split()
    return parts[0] if parts else ""


def _save_rescued(lane: Path, branch: str, env: dict, when: Optional[float] = None,
                  run: str = "", attempts: int = 4) -> Optional[dict]:
    """Push local-only commits to a rescue branch before a resumed lane is reset (ENG-117).

    Returns ``{"commits": n, "branch": "wip/<branch>-rescue-<date>-<run tail>"}``, or None when
    there is nothing local. A name origin already holds is left to the rescue that took it and
    the next name is tried (up to ``attempts``), so no rescue ever overwrites an earlier one. A
    push refused for any other reason raises :class:`RescueError` and leaves the lane as it is.
    """
    count = _local_only_commits(lane, branch, env)
    if count <= 0:
        return None
    head = _git(lane, ["rev-parse", "HEAD"], env)
    tries = max(1, int(attempts))
    for attempt in range(tries):
        target = rescue_branch(branch, when, run, attempt)
        held = _remote_head(lane, target, env)
        if held:
            if held == head:
                return {"commits": count, "branch": target}  # an earlier try already saved this
            continue  # another rescue owns this name; it keeps its commits
        try:
            _git(lane, ["push", "origin", f"HEAD:refs/heads/{target}"], env)
        except WorkspaceError as exc:
            if _remote_head(lane, target, env):
                continue  # taken between the check and the push: on to the next name
            raise RescueError(f"could not save {count} local commit(s) to {target}: {exc}",
                              commits=count, branch=branch, target=target) from exc
        return {"commits": count, "branch": target}
    raise RescueError(
        f"could not save {count} local commit(s): every rescue name for {branch} was already "
        f"taken on origin (tried {tries})",
        commits=count, branch=branch, target=rescue_branch(branch, when, run))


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


_GITHUB_TOKEN_LINE = re.compile(r"^\s*(?:export\s+)?(GH_TOKEN|GITHUB_TOKEN|TALVAN_GITHUB_TOKEN)\s*=")


def profile_env_file(env: Optional[dict] = None) -> Path:
    """The one ``.env`` the Hermes turn loads: the one in its ``HERMES_HOME``.

    Profiles are islands, so a named profile never reads the real home's ``.env``; checking more
    files than Hermes loads would refuse a run over a token that was never going to be used.
    """
    env = os.environ if env is None else env
    return Path(env.get("HERMES_HOME") or os.path.expanduser("~/.hermes")) / ".env"


def shadowed_github_token(env_file: Path) -> Optional[tuple[str, int]]:
    """The GitHub token assignment in ``env_file`` as ``(name, line)``, or None.

    Hermes writes every key in the profile's ``.env`` over the environment it started with
    (``hermes_cli.config.reload_env``: a deliberate ``.env`` edit beats a value inherited from the
    parent shell), and its launch-only exceptions are a fixed list without GitHub tokens. So such
    a line replaces the run's installation token inside the turn: ``gh pr create`` opens the pull
    request as the person, and under a last-pusher approval rule they can never approve it
    themselves (ENG-228). An empty value counts: it still replaces the run's token, with nothing.
    A commented-out line is not an assignment. ``TALVAN_GITHUB_TOKEN`` counts too: the askpass
    script reads it for git pushes.
    """
    try:
        lines = env_file.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return None
    for number, line in enumerate(lines, 1):
        match = _GITHUB_TOKEN_LINE.match(line)
        if match:
            return match.group(1), number
    return None


def guard_run_token(github: dict) -> None:
    """Refuse a run whose token the profile's ``.env`` would replace, naming the line to delete.

    Only a run that has a token can be shadowed. Without one, a ``GH_TOKEN`` line in the ``.env``
    is the machine's own credential, which the no-token fallback path relies on.
    """
    if not str((github or {}).get("token") or "").strip():
        return
    env_file = profile_env_file()
    shadow = shadowed_github_token(env_file)
    if shadow is None:
        return
    name, number = shadow
    raise TokenShadowed(
        f"This seat's profile .env sets {name} ({env_file}:{number}). Hermes loads that file over "
        "the run's own GitHub token, so the pull request would be opened under your account, and "
        f"you could never approve it. Delete or comment out that {name} line, then ask again."
    )


def _git(lane: Path, args: list[str], env: dict, timeout: int = 180) -> str:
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
    rescue: Optional[dict] = None
    if resume and prev_branch:
        # The wake owns this branch: keep its commits and any uncommitted work in the lane.
        try:
            try:
                _git(lane_path, ["fetch", "origin", prev_branch, "--quiet"], env)
            except WorkspaceError:
                pass
            try:
                _git(lane_path, ["rev-parse", "--verify", "--quiet", f"origin/{prev_branch}"], env)
                remote = True
            except WorkspaceError:
                remote = False
            # Local-only commits are pushed to a rescue branch before the reset below drops
            # them; a refused push stops the run with the lane left exactly as it is (ENG-117).
            # The rescue is named for this run, so a second rescue of the branch keeps the first.
            saved = _save_rescued(lane_path, prev_branch, env, run=run) if remote else None
            _git(lane_path, ["checkout", "-B", prev_branch, f"origin/{prev_branch}"], env)
            branch = prev_branch
            rescue = saved
        except RescueError:
            raise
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
    ws = {"host": host, "branch": branch, "worktree": str(lane_path)}
    if rescue:
        ws["rescue"] = rescue
    return ws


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
