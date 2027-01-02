"""A lane that will not reset never starts a turn with no lane (ENG-312).

The seat used to log one warning and run the turn with no working directory, so the agent went
looking for a worktree of its own. Now it names the file that blocked the lane, tries the next
free lane, and when none is left gives the run back with that file in the reason.
"""

import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_e2e import SeatCase  # noqa: E402

from talvan_linked import supervisor  # noqa: E402


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


class LaneReset(SeatCase):
    def setUp(self):
        super().setUp()
        self.repo_root = self.home / "repos"
        origin = self.repo_root / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
        seed = self.repo_root / "seed"
        subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True)
        for key, val in (("user.name", "Test"), ("user.email", "test@example.com")):
            git(seed, "config", key, val)
        (seed / "README.md").write_text("hello\n")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "seed")
        git(seed, "branch", "-M", "main")
        git(seed, "push", "-q", "origin", "main")
        subprocess.run(["git", "-C", str(origin), "symbolic-ref", "HEAD", "refs/heads/main"],
                       check=True)
        self.lanes = self.repo_root / "lanes"
        self.lanes.mkdir()
        for name in ("lane1", "lane2"):
            subprocess.run(["git", "clone", "-q", str(origin), str(self.lanes / name)], check=True)
            git(self.lanes / name, "config", "user.name", "Test")
            git(self.lanes / name, "config", "user.email", "test@example.com")

    def lock(self, lane: str) -> Path:
        path = self.lanes / lane / ".git" / "index.lock"
        path.write_text("")
        return path

    def seat_with_lanes(self):
        return self.seat(lanes_dir=str(self.lanes), concurrency=1)

    def test_a_locked_lane_falls_over_to_the_next_free_one(self):
        self.lock("lane1")
        self.mock.queue_session("Fix the header row in ENG-412")
        self.answers("Fixed on the branch.")

        code = self.seat_with_lanes().run_forever(once=True)

        self.assertEqual(code, 0)
        self.assertEqual(len(self.mock.step_bodies()), 1, "the turn ran on the next lane")
        brief = self.briefs()
        self.assertIn(str(self.lanes / "lane2"), brief, "the brief names lane2 as the worktree")
        self.assertNotIn(str(self.lanes / "lane1"), brief)
        kinds = [e["kind"] for e in supervisor.read_events(50)]
        self.assertIn("workspace.failed", kinds)
        failed = [e for e in supervisor.read_events(50) if e["kind"] == "workspace.failed"][0]
        self.assertEqual(failed.get("lane"), "lane1")
        self.assertIn("index.lock", failed.get("blocker") or "")

    def test_when_every_lane_is_blocked_no_turn_runs_and_the_reason_names_the_file(self):
        lock = self.lock("lane1")
        self.lock("lane2")
        self.mock.queue_session("Fix the header row in ENG-412")
        self.answers("Fixed on the branch.")

        code = self.seat_with_lanes().run_forever(once=True)

        self.assertEqual(code, 0)
        self.assertEqual(self.mock.step_bodies(), [], "no turn ran with no lane")
        self.assertFalse((self.home / "briefs.log").exists(), "no brief was written")
        self.assertIn("agr_test", self.mock.ended, "the wake was given back")
        body = self.mock.ended_bodies[-1]
        reason = body.get("error") or ""
        self.assertIn("No lane could be reset", reason)
        self.assertIn(os.path.realpath(str(lock)), reason)
        events = supervisor.read_events(50)
        no_lane = [e for e in events if e["kind"] == "workspace.no_lane"]
        self.assertEqual(len(no_lane), 1)
        self.assertIn("No lane could be reset", no_lane[0]["reason"])
        # The run fails through the same path a stopped turn takes, so the seat's events name
        # the reason on the run and not only on the wake it gave back.
        failed = [e for e in events if e["kind"] == "turn.failed"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].get("failure_kind"), "no_lane")
        self.assertIn("No lane could be reset", failed[0].get("error") or "")

    def test_an_ending_that_fails_is_given_back_again_never_closed_as_answer(self):
        # The first /end is refused; the seat must not fall through to a plain `end`, which
        # Talvan would read as the run finishing without an error.
        self.lock("lane1")
        self.lock("lane2")
        self.mock.queue_session("Fix the header row in ENG-412")
        self.mock.end_failures = 1

        self.seat_with_lanes().run_forever(once=True)

        self.assertEqual(self.mock.step_bodies(), [], "no turn ran with no lane")
        self.assertGreaterEqual(len(self.mock.ended_bodies), 2,
                                "the failed ending was given back again")
        last = self.mock.ended_bodies[-1]
        self.assertIn("No lane could be reset", last.get("error") or "")
        self.assertEqual(self.mock.session["state"], "failed")

    def test_an_extra_locked_lane_is_tried_and_reported(self):
        # lane1 is locked; lane2 is the only one left and resets clean. The run works there.
        self.lock("lane1")
        self.mock.queue_session("Fix ENG-412")
        self.answers("Done.")

        self.seat_with_lanes().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertIn("lane2", self.briefs())


if __name__ == "__main__":
    unittest.main()
