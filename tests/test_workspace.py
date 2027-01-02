"""The coding seat's workspace: lanes, branches, the run token and the brief's repo section."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from talvan_linked import workspace  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402
from talvan_linked.hermes_turn import hermes_argv  # noqa: E402
from talvan_linked import prompt as prompt_mod  # noqa: E402
from test_owner_gate import GateCase  # noqa: E402  (the seat harness: mock Talvan, fake Hermes)


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


def seed_origin(origin: Path) -> None:
    """A bare origin with one commit on ``main``, as a lane's remote."""
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    subprocess.run(["git", "-C", str(origin), "symbolic-ref", "HEAD", "refs/heads/main"], check=True)
    seed = origin.parent / "seed"
    subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True)
    for k, v in (("user.name", "Test"), ("user.email", "test@example.com")):
        git(seed, "config", k, v)
    (seed / "README.md").write_text("hello\n")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "seed")
    git(seed, "branch", "-M", "main")
    git(seed, "push", "-q", "origin", "main")
    shutil.rmtree(seed)


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="talvan-ws-")
        self.root = Path(self.tmp.name)
        origin = self.root / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
        seed = self.root / "seed"
        subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True)
        for k, v in (("user.name", "Test"), ("user.email", "test@example.com")):
            git(seed, "config", k, v)
        (seed / "README.md").write_text("hello\n")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "seed")
        git(seed, "branch", "-M", "main")
        git(seed, "push", "-q", "origin", "main")
        subprocess.run(["git", "-C", str(origin), "symbolic-ref", "HEAD", "refs/heads/main"], check=True)
        self.lanes = self.root / "lanes"
        self.lanes.mkdir()
        for name in ("lane1", "lane2"):
            subprocess.run(["git", "clone", "-q", str(origin), str(self.lanes / name)], check=True)
            git(self.lanes / name, "config", "user.name", "Test")
            git(self.lanes / name, "config", "user.email", "test@example.com")
        self.github = {
            "repo": "Talvan-App/mono",
            "remote": str(origin),
            "token": "ghs_test_token",
            "permissions": {"contents": "write", "pull_requests": "write"},
            "branch_prefix": "seat/patch/",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_lanes_are_claimed_one_run_each(self):
        pool = workspace.LanePool(str(self.lanes))
        a = pool.acquire()
        b = pool.acquire()
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        self.assertNotEqual(a.name, b.name)
        a.release()
        again = pool.acquire()
        self.assertEqual(again.name, a.name)
        again.release()
        b.release()

    def test_seat_prefix_slugs_the_handle(self):
        self.assertEqual(workspace.seat_prefix("Patch"), "seat/patch/")
        self.assertEqual(workspace.seat_prefix("  Triage Bot "), "seat/triage-bot/")
        self.assertEqual(workspace.seat_prefix(""), "seat/agent/")

    def test_a_coding_run_without_a_token_gets_a_local_lane_and_branch(self):
        lane = self.lanes / "lane2"
        gh = {"branch_prefix": workspace.seat_prefix("patch")}
        ws = workspace.prepare(lane, gh, resume=False, run="agr_abc123456789",
                               task="ENG-194: Needs you", settings=Settings())
        self.assertEqual(ws["branch"], "seat/patch/eng-194-23456789")
        self.assertEqual(git(lane, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), ws["branch"])
        ws["no_github"] = True
        env = workspace.turn_env(gh, ws, lane)
        self.assertNotIn("TALVAN_GITHUB_TOKEN", env)
        self.assertNotIn("GIT_ASKPASS", env, "no askpass when there is no run token")
        self.assertEqual(env["TALVAN_WORKSPACE_NO_GITHUB"], "1")

    def test_brief_without_a_token_names_the_branch_and_the_honest_stop(self):
        ctx = {
            "agent": {"name": "Patch", "handle": "patch"},
            "session": {"title": "ENG-194", "product": "tracker"},
            "task": "Work on ENG-194",
            "talvan_workspace": {"branch": "seat/patch/eng-194-abc", "worktree": "/w/lane2",
                                 "host": "Mac Studio", "no_github": True},
        }
        brief = prompt_mod.build_prompt(ctx)
        self.assertIn("## Your repository and branch (no run token)", brief)
        self.assertIn("seat/patch/eng-194-abc", brief)
        self.assertIn("If pushing is refused", brief)
        self.assertIn("Never merge a pull request", brief)

    def test_branch_name_leads_with_the_issue(self):
        self.assertEqual(
            workspace.branch_name("seat/patch/", "agr_abc123456789", "ENG-193: fix it"),
            "seat/patch/eng-193-23456789")
        self.assertTrue(workspace.branch_name("seat/patch", "agr_x", "no issue here")
                        .startswith("seat/patch/run-"))

    def test_prepare_cuts_a_new_branch_and_resume_keeps_work(self):
        lane = self.lanes / "lane1"
        ws = workspace.prepare(lane, self.github, resume=False, run="agr_abc123456789",
                               task="ENG-186: flaky bench", settings=Settings(workspace_host="Mac Studio"))
        self.assertEqual(ws["branch"], "seat/patch/eng-186-23456789")
        self.assertEqual(ws["host"], "Mac Studio")
        self.assertEqual(git(lane, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), ws["branch"])
        # Uncommitted work on the branch survives a resumed wake on the same branch.
        (lane / "WIP.txt").write_text("keep me\n")
        ws2 = workspace.prepare(lane, self.github, resume=True, prev_workspace=ws,
                                run="agr_def", task="ENG-186: flaky bench", settings=Settings())
        self.assertEqual(ws2["branch"], ws["branch"])
        self.assertTrue((lane / "WIP.txt").exists(), "a resumed lane keeps uncommitted work")
        self.assertNotIn("rescue", ws2, "nothing local-only, nothing to rescue")

    def _lane_with_a_local_commit(self):
        """A lane on a branch the remote has, holding one commit that origin does not."""
        lane = self.lanes / "lane1"
        ws = workspace.prepare(lane, self.github, resume=False, run="agr_abc123456789",
                               task="ENG-186: flaky bench", settings=Settings())
        branch = ws["branch"]
        pushed = git(lane, "push", "-q", "origin", branch)
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        (lane / "WIP.txt").write_text("local work\n")
        git(lane, "add", "WIP.txt")
        made = git(lane, "commit", "-q", "-m", "local only")
        self.assertEqual(made.returncode, 0, made.stderr)
        return lane, ws, branch

    def test_a_resumed_lane_saves_local_commits_to_a_rescue_branch(self):
        lane, ws, branch = self._lane_with_a_local_commit()
        local_head = git(lane, "rev-parse", "HEAD").stdout.strip()
        ws2 = workspace.prepare(lane, self.github, resume=True, prev_workspace=ws,
                                run="agr_01a2b987f1c97338858dcb20a045ff4e",
                                task="ENG-186: flaky bench", settings=Settings())
        target = f"wip/{branch}-rescue-{workspace.utc_date()}-a045ff4e"
        self.assertEqual(ws2.get("rescue"), {"commits": 1, "branch": target})
        # the commits are on the remote under the rescue branch...
        saved = git(self.root / "origin.git", "rev-parse", "--verify", f"refs/heads/{target}")
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.assertEqual(saved.stdout.strip(), local_head)
        # ...and the lane is back on the branch exactly as origin has it.
        self.assertEqual(ws2["branch"], branch)
        self.assertEqual(git(lane, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), branch)
        self.assertEqual(git(lane, "rev-parse", "HEAD").stdout.strip(),
                         git(lane, "rev-parse", f"origin/{branch}").stdout.strip())
        self.assertFalse((lane / "WIP.txt").exists())

    def test_a_refused_rescue_push_stops_cleanly_and_leaves_the_lane_untouched(self):
        lane, ws, branch = self._lane_with_a_local_commit()
        head = git(lane, "rev-parse", "HEAD").stdout.strip()
        hook = self.root / "origin.git" / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'refused by test' >&2\nexit 1\n")
        hook.chmod(0o755)
        with self.assertRaises(workspace.RescueError) as caught:
            workspace.prepare(lane, self.github, resume=True, prev_workspace=ws,
                              run="agr_01a2b9000000000000000000deadbeef",
                              task="ENG-186: flaky bench", settings=Settings())
        err = caught.exception
        self.assertEqual(err.commits, 1)
        self.assertEqual(err.branch, branch)
        self.assertEqual(err.target, f"wip/{branch}-rescue-{workspace.utc_date()}-deadbeef")
        # the lane is exactly as it was: same commit, the work still there, nothing pushed
        self.assertEqual(git(lane, "rev-parse", "HEAD").stdout.strip(), head)
        self.assertEqual(git(lane, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), branch)
        self.assertTrue((lane / "WIP.txt").exists())
        self.assertEqual(git(self.root / "origin.git", "for-each-ref", "--format=%(refname:short)",
                             "refs/heads/wip").stdout.strip(), "")

    def _another_local_commit(self, lane, text):
        (lane / "WIP.txt").write_text(text)
        git(lane, "add", "WIP.txt")
        made = git(lane, "commit", "-q", "-m", text.strip())
        self.assertEqual(made.returncode, 0, made.stderr)
        return git(lane, "rev-parse", "HEAD").stdout.strip()

    def test_the_rescue_name_carries_the_date_and_the_rescuing_run(self):
        branch = "seat/patch/eng-186-23456789"
        when = 1797120000.0
        date = workspace.utc_date(when)
        self.assertEqual(
            workspace.rescue_branch(branch, when, "agr_01a2b987f1c97338858dcb20a045ff4e"),
            f"wip/{branch}-rescue-{date}-a045ff4e", "the rescuing run's tail, as branch_name takes it")
        self.assertEqual(workspace.rescue_branch(branch, when), f"wip/{branch}-rescue-{date}",
                         "no run named: the date alone")
        self.assertEqual(workspace.rescue_branch(branch, when, "agr_1", attempt=1),
                         f"wip/{branch}-rescue-{date}-agr1-2", "a taken name gets the next number")

    def test_a_second_rescue_of_one_branch_on_one_day_gets_its_own_name(self):
        lane, ws, branch = self._lane_with_a_local_commit()
        first_head = git(lane, "rev-parse", "HEAD").stdout.strip()
        date = workspace.utc_date()
        ws2 = workspace.prepare(lane, self.github, resume=True, prev_workspace=ws,
                                run="agr_01a2b987f1c97338858dcb20a045ff4e",
                                task="ENG-186: flaky bench", settings=Settings())
        first = f"wip/{branch}-rescue-{date}-a045ff4e"
        self.assertEqual(ws2.get("rescue"), {"commits": 1, "branch": first})
        # The lane diverges again the same day and another run resumes it: its own name.
        second_head = self._another_local_commit(lane, "more local work\n")
        ws3 = workspace.prepare(lane, self.github, resume=True, prev_workspace=ws2,
                                run="agr_01a2b9000000000000000000bbbbbbbb",
                                task="ENG-186: flaky bench", settings=Settings())
        second = f"wip/{branch}-rescue-{date}-bbbbbbbb"
        self.assertEqual(ws3.get("rescue"), {"commits": 1, "branch": second})
        origin = self.root / "origin.git"
        self.assertEqual(git(origin, "rev-parse", "--verify", f"refs/heads/{first}").stdout.strip(),
                         first_head, "the first rescue keeps its own commits")
        self.assertEqual(git(origin, "rev-parse", "--verify", f"refs/heads/{second}").stdout.strip(),
                         second_head, "the second rescue holds the later commit")
        self.assertEqual(git(lane, "rev-parse", "HEAD").stdout.strip(),
                         git(lane, "rev-parse", f"origin/{branch}").stdout.strip(),
                         "the lane is back on the branch")

    def test_a_rescue_never_overwrites_a_name_origin_already_holds(self):
        lane, ws, branch = self._lane_with_a_local_commit()
        first_head = git(lane, "rev-parse", "HEAD").stdout.strip()
        date = workspace.utc_date()
        taken = f"wip/{branch}-rescue-{date}"
        # No run named, so both rescues want the same name on the same day.
        ws2 = workspace.prepare(lane, self.github, resume=True, prev_workspace=ws, run="",
                                task="ENG-186: flaky bench", settings=Settings())
        self.assertEqual(ws2.get("rescue"), {"commits": 1, "branch": taken})
        second_head = self._another_local_commit(lane, "more local work\n")
        ws3 = workspace.prepare(lane, self.github, resume=True, prev_workspace=ws2, run="",
                                task="ENG-186: flaky bench", settings=Settings())
        self.assertEqual(ws3.get("rescue"), {"commits": 1, "branch": f"{taken}-2"})
        origin = self.root / "origin.git"
        self.assertEqual(git(origin, "rev-parse", "--verify", f"refs/heads/{taken}").stdout.strip(),
                         first_head, "the first rescue is not overwritten")
        self.assertEqual(git(origin, "rev-parse", "--verify", f"refs/heads/{taken}-2").stdout.strip(),
                         second_head)
        # A rescue repeated for commits origin already holds under that name is done, not refused.
        git(lane, "reset", "-q", "--hard", first_head)
        env = workspace.git_env(self.github, self.lanes)
        again = workspace._save_rescued(lane, branch, env, run="")
        self.assertEqual(again, {"commits": 1, "branch": taken})
        self.assertEqual(
            git(origin, "for-each-ref", "--format=%(refname:short)", "refs/heads/wip").stdout.split(),
            [taken, f"{taken}-2"], "no third name for a rescue already on origin")

    def test_a_fresh_branch_still_resets_the_lane_without_a_rescue(self):
        lane = self.lanes / "lane1"
        (lane / "stale.txt").write_text("old work\n")
        git(lane, "add", "stale.txt")
        git(lane, "commit", "-q", "-m", "stale work")
        ws = workspace.prepare(lane, self.github, resume=False, run="agr_abc123456789",
                               task="ENG-186: flaky bench", settings=Settings())
        self.assertNotIn("rescue", ws)
        self.assertFalse((lane / "stale.txt").exists(), "a fresh branch starts clean")
        self.assertEqual(git(lane, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
                         ws["branch"])
        self.assertEqual(git(self.root / "origin.git", "for-each-ref", "--format=%(refname:short)",
                             "refs/heads/wip").stdout.strip(), "")

    def test_the_rescue_note_passes_the_note_rule_and_keeps_names_in_details(self):
        from talvan_linked import notes  # noqa: E402
        branch = "seat/patch/eng-186-23456789"
        target = f"wip/{branch}-rescue-2026-12-28"
        call = workspace.rescue_note({"commits": 3, "branch": target}, "ENG-186", branch)
        self.assertEqual(call["name"], "tracker_comment_issue")
        self.assertEqual(call["input"]["issue"], "ENG-186")
        self.assertLessEqual(len(call["why"]), 200)
        self.assertIsNone(notes.refusal(call["input"]["summary"]))
        self.assertIn("3 local commits were not on the remote branch", call["input"]["summary"])
        self.assertNotIn(target, call["input"]["summary"])
        self.assertIn(target, call["input"]["details"])
        one = workspace.rescue_note({"commits": 1, "branch": target}, "ENG-186", branch)
        self.assertIn("1 local commit was", one["input"]["summary"])
        self.assertIsNone(notes.refusal(one["input"]["summary"]))
        failed = workspace.rescue_note({"commits": 2, "branch": target, "failed": True,
                                        "error": "could not push"}, "ENG-186", branch)
        self.assertIsNone(notes.refusal(failed["input"]["summary"]))
        self.assertIn("could not be saved", failed["input"]["summary"])
        self.assertIn("could not push", failed["input"]["details"])
        self.assertIsNone(workspace.rescue_note({"commits": 1, "branch": target}, "", branch),
                          "no issue named, no comment")

    def test_turn_env_hands_the_token_over_without_a_prompt(self):
        lane = self.lanes / "lane1"
        ws = {"branch": "seat/patch/eng-1-abc", "worktree": str(lane), "host": "Mac Studio"}
        env = workspace.turn_env(self.github, ws, lane)
        self.assertEqual(env["TALVAN_GITHUB_TOKEN"], "ghs_test_token")
        self.assertEqual(env["GH_TOKEN"], "ghs_test_token")
        self.assertEqual(env["TALVAN_WORKSPACE_BRANCH"], "seat/patch/eng-1-abc")
        self.assertTrue(Path(env["GIT_ASKPASS"]).exists())
        self.assertEqual(os.stat(env["GIT_ASKPASS"]).st_mode & 0o777, 0o700)

    def test_find_pr_url(self):
        self.assertEqual(workspace.find_pr_url("opened https://github.com/Talvan-App/mono/pull/3301 done"),
                         "https://github.com/Talvan-App/mono/pull/3301")
        self.assertEqual(workspace.find_pr_url("nothing"), "")

    def test_a_github_token_assignment_in_the_profile_env_is_a_shadow(self):
        env = self.root / ".env"
        env.write_text("# GH_TOKEN=commented out\nOPENAI_API_KEY=sk_x\n  export GITHUB_TOKEN=\"ghp_mine\"\n",
                       encoding="utf-8")
        self.assertEqual(workspace.shadowed_github_token(env), ("GITHUB_TOKEN", 3))
        env.write_text("GH_TOKEN=\n", encoding="utf-8")
        self.assertEqual(workspace.shadowed_github_token(env), ("GH_TOKEN", 1),
                         "an empty value still replaces the run token, with nothing")
        env.write_text("GITHUB_TOKEN_EXTRA=noise\n", encoding="utf-8")
        self.assertIsNone(workspace.shadowed_github_token(env), "only the names the seat uses")
        env.write_text("export TALVAN_GITHUB_TOKEN=ghp_mine\n", encoding="utf-8")
        self.assertEqual(workspace.shadowed_github_token(env), ("TALVAN_GITHUB_TOKEN", 1),
                         "the askpass script reads TALVAN_GITHUB_TOKEN for git pushes")
        env.unlink()
        self.assertIsNone(workspace.shadowed_github_token(env), "no .env, no shadow")

    def test_the_profile_env_is_the_one_in_hermes_home(self):
        self.assertEqual(workspace.profile_env_file({"HERMES_HOME": "/h/profiles/patch"}),
                         Path("/h/profiles/patch/.env"))

    def test_the_guard_refuses_only_a_run_that_has_a_token(self):
        home = self.root / "home"
        home.mkdir()
        env_file = home / ".env"
        env_file.write_text("TALVAN_RUNTIME_TOKEN=tvr_x\nGH_TOKEN=ghp_mine\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(home)}):
            with self.assertRaises(workspace.TokenShadowed) as caught:
                workspace.guard_run_token(self.github)
            # No run token: the line is the machine's own credential for the fallback path.
            workspace.guard_run_token({"branch_prefix": "seat/patch/"})
            workspace.guard_run_token({"token": "  "})
            env_file.write_text("TALVAN_RUNTIME_TOKEN=tvr_x\n", encoding="utf-8")
            workspace.guard_run_token(self.github)
        message = str(caught.exception)
        self.assertIn(f"{env_file}:2", message)
        self.assertIn("GH_TOKEN", message)
        self.assertIn("Delete or comment out", message)
        self.assertNotIn("ghp_mine", message, "the shadowing token is never repeated")

    def test_brief_names_the_repo_branch_and_rules(self):
        ctx = {
            "agent": {"name": "Patch", "handle": "patch"},
            "session": {"title": "ENG-186", "product": "tracker"},
            "task": "Work on ENG-186",
            "github": self.github,
            "talvan_workspace": {"branch": "seat/patch/eng-186-abc", "worktree": "/w/lane1",
                                 "host": "Mac Studio"},
        }
        brief = prompt_mod.build_prompt(ctx)
        self.assertIn("## Your repository and branch", brief)
        self.assertIn("Seat/patch".lower(), brief.lower())
        self.assertIn("git push origin seat/patch/eng-186-abc", brief)
        self.assertIn("Never merge a pull request", brief)
        self.assertNotIn("ghs_test_token", brief, "the token is never printed in the brief")

    def test_argv_continues_the_named_thread(self):
        settings = Settings(thread_continue=True, model="m", provider="p")
        argv = hermes_argv(settings, query_file="brief.md", continue_name="talvan-ags_1")
        i = argv.index("--continue")
        self.assertEqual(argv[i + 1], "talvan-ags_1")
        self.assertIn("--create-if-missing", argv)
        self.assertNotIn("--continue", hermes_argv(settings, query_file="brief.md"))


class TokenShadowThroughTheSeat(GateCase):
    """A run token the profile's .env would replace stops the run before any turn (ENG-228)."""

    def setUp(self):
        super().setUp()
        self.origin = self.home / "origin.git"
        seed_origin(self.origin)
        self.lanes = self.home / "lanes"
        self.lanes.mkdir()
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.lanes / "lane1")], check=True)

    def github(self) -> dict:
        return {"repo": "Talvan-App/mono", "remote": str(self.origin), "token": "ghs_run_token",
                "branch_prefix": "seat/fixer/"}

    def test_a_shadowed_token_ends_the_run_with_the_line_to_delete(self):
        (self.home / ".env").write_text("TALVAN_RUNTIME_TOKEN=tvr_x\nGH_TOKEN=ghp_mine\n",
                                        encoding="utf-8")
        self.mock.queue_session("ENG-228: open the pull request")
        self.mock.contexts["ags_test"]["github"] = self.github()
        self.answers("This must never be produced.")

        self.seat(lanes_dir=str(self.lanes)).run_forever(once=True)

        self.assertEqual(self.briefs(), "", "no turn ran, so no brief was written")
        self.assertIn("agr_test", self.mock.ended)
        error = self.mock.ended_bodies[-1].get("error") or ""
        self.assertIn(f"{self.home / '.env'}:2", error)
        self.assertIn("GH_TOKEN", error)
        self.assertIn("Delete or comment out", error)
        self.assertNotIn("ghp_mine", error)
        lane = workspace.LanePool(str(self.lanes)).acquire()
        self.assertIsNotNone(lane, "the lane went back to the pool")
        if lane is not None:
            lane.release()

    def test_a_refused_run_whose_ending_fails_is_retried_with_the_reason(self):
        # Graphify on PR 31: when the refusal's end call failed, neither ended_early nor finished
        # was set and the finally closed the run with a plain end, as if it had answered.
        (self.home / ".env").write_text("GH_TOKEN=ghp_mine\n", encoding="utf-8")
        self.mock.queue_session("ENG-228: open the pull request")
        self.mock.contexts["ags_test"]["github"] = self.github()
        self.answers("This must never be produced.")
        self.mock.end_failures = 1

        self.seat(lanes_dir=str(self.lanes)).run_forever(once=True)

        self.assertEqual(len(self.mock.ended_bodies), 2, "refused once, then retried")
        for body in self.mock.ended_bodies:
            self.assertIn("GH_TOKEN", body.get("error") or "", "every end carries the reason")
        self.assertEqual(self.mock.session["state"], "failed")
        self.assertEqual(self.briefs(), "")

    def test_a_refused_run_whose_retry_fails_stays_open_never_answered(self):
        (self.home / ".env").write_text("GH_TOKEN=ghp_mine\n", encoding="utf-8")
        self.mock.queue_session("ENG-228: open the pull request")
        self.mock.contexts["ags_test"]["github"] = self.github()
        self.answers("This must never be produced.")
        self.mock.end_failures = 2

        self.seat(lanes_dir=str(self.lanes)).run_forever(once=True)

        self.assertEqual(len(self.mock.ended_bodies), 2, "the finally retried with the reason")
        for body in self.mock.ended_bodies:
            self.assertIn("GH_TOKEN", body.get("error") or "",
                          "a plain end here would read as answered")
        self.assertNotIn(self.mock.session["state"], ("done", "answered"),
                         "the run is left open for Talvan to fail it")

    def test_without_a_run_token_the_env_line_is_the_machines_own_credential(self):
        (self.home / ".env").write_text("GH_TOKEN=ghp_mine\n", encoding="utf-8")
        self.mock.queue_session("ENG-228: work the branch")
        self.answers("Pushed to the branch.")

        self.seat(lanes_dir=str(self.lanes)).run_forever(once=True)

        self.assertIn("## Your repository and branch (no run token)", self.briefs(),
                      "the turn ran on the no-token fallback, as before")
        self.assertNotIn("ghp_mine", self.briefs(), "the machine's token is never in the brief")


if __name__ == "__main__":
    unittest.main()
