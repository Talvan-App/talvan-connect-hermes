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
