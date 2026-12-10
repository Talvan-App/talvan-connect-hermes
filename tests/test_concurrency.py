"""Several runs at once: the seat's slots, the gates inside each, and the status file.

The serial path is covered by test_e2e. These tests prove that a second wake is
claimed while the first is still thinking, that both runs are gated and posted
independently, and that the status file can describe more than one run without
losing either.
"""

import json
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tests.test_e2e import SeatCase  # noqa: E402
from talvan_linked.supervisor import Status  # noqa: E402


class ParallelRuns(SeatCase):
    def test_two_wakes_are_driven_at_the_same_time_in_separate_slots(self):
        first = self.mock.queue_session("First parallel session")
        second = self.mock.queue_session("Second parallel session")
        os.environ["TALVAN_FAKE_BARRIER"] = "2"
        os.environ["TALVAN_FAKE_BARRIER_DIR"] = str(self.home / "barrier")
        os.environ["TALVAN_FAKE_BARRIER_TIMEOUT"] = "5"
        os.environ["TALVAN_FAKE_TIMES"] = str(self.home / "turn-times.jsonl")
        self.answers("Done.")

        seat = self.seat(concurrency=2)
        runner = threading.Thread(target=seat.run_forever, kwargs={"once": False}, daemon=True)
        runner.start()
        try:
            deadline = time.time() + 20
            while time.time() < deadline and len(self.mock.step_bodies()) < 2:
                time.sleep(0.05)
        finally:
            seat.stop_event.set()
            seat.cancel_workers()
            runner.join(timeout=10)
        self.assertFalse(runner.is_alive(), "the seat did not stop")

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 2, "both sessions got their answer")
        self.assertEqual({step["run"] for step in steps}, {first["id"], second["id"]})
        self.assertEqual(set(self.mock.ended), {first["id"], second["id"]})

        times = [json.loads(line) for line in
                 (self.home / "turn-times.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(times), 2)
        left, right = sorted(times, key=lambda row: row["start"])
        self.assertLess(left["start"], right["end"], "the turns overlapped in time")
        self.assertLess(right["start"], left["end"], "the turns overlapped in time")

        status = json.loads((self.home / "plugin-data" / "talvan-linked-seat" /
                             "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["concurrency"], 2)
        self.assertEqual(status["active"], [], "both slots went idle")
        self.assertEqual(status["turns"], 2)
        self.assertEqual(status["steps"], 2)

    def test_concurrency_one_keeps_the_runs_serial(self):
        self.mock.queue_session("First serial session")
        self.mock.queue_session("Second serial session")
        self.answers("Done.")

        seat = self.seat(concurrency=1)
        runner = threading.Thread(target=seat.run_forever, kwargs={"once": False}, daemon=True)
        runner.start()
        try:
            deadline = time.time() + 20
            while time.time() < deadline and len(self.mock.step_bodies()) < 2:
                time.sleep(0.05)
        finally:
            seat.stop_event.set()
            seat.cancel_workers()
            runner.join(timeout=10)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0]["run"], "agr_test")
        self.assertEqual(steps[1]["run"], "agr_test_2")
        status = json.loads((self.home / "plugin-data" / "talvan-linked-seat" /
                             "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["concurrency"], 1)
        self.assertEqual(status["active"], [])


class StatusFile(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self.tmp.name
        self.status = Status()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self.old
        self.tmp.cleanup()

    def test_two_runs_are_listed_and_either_can_finish_first(self):
        self.status.begin_run("agr_a", session="ags_a", task="First")
        self.status.begin_run("agr_b", session="ags_b", task="Second")
        self.status.heartbeat("agr_a", {"elapsed_seconds": 3})
        self.assertEqual({r["run"] for r in self.status.active_runs()}, {"agr_a", "agr_b"})
        self.assertEqual(self.status.data["state"], "working")

        self.status.end_run("agr_a")
        self.assertEqual([r["run"] for r in self.status.active_runs()], ["agr_b"])
        self.assertEqual(self.status.data["state"], "working")

        self.status.end_run("agr_b")
        self.assertEqual(self.status.active_runs(), [])
        self.assertEqual(self.status.data["state"], "idle")


if __name__ == "__main__":
    unittest.main()
