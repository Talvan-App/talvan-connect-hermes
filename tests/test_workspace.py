"""The coding seat's workspace: lanes, branches, the run token and the brief's repo section."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from talvan_linked import workspace  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402
from talvan_linked.hermes_turn import hermes_argv  # noqa: E402
from talvan_linked import prompt as prompt_mod  # noqa: E402


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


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


if __name__ == "__main__":
    unittest.main()
