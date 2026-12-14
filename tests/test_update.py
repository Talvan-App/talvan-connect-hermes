"""A plugin update waits for the run in flight, then brings the seat back by itself.

The incident (ENG-105): `hermes plugins update` replaced the plugin tree while an
ask was mid-turn. The running supervisor kept the old modules, the next turn ran
on a half-swapped tree, the model turn died, and the supervisor stopped with
nothing to start it again. A tidy exit is not restarted by launchd
(`KeepAlive.SuccessfulExit = false`), and a hand-started seat is not restarted by
anything at all.

The answers here are the ones the issue asks for:

  * an update found mid-run is recorded and applied only after the run ends;
  * the seat comes back on the new code by itself (a re-exec, not a clean exit);
  * a run that loses its turn to a stop ends failed with a plain reason and posts
    nothing, so it is never mistaken for answered.
"""

import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tests.test_e2e import SeatCase  # noqa: E402

NEW_VERSION = "9.9.9"


class AnUpdateWaitsForTheRun(SeatCase):
    def test_an_update_found_mid_run_is_applied_only_after_the_run_ends(self):
        first = self.mock.queue_session("An ask that is already working")
        self.mock.queue_session("A second ask waiting for a slot")
        self.answers("Done.")
        os.environ["TALVAN_FAKE_SLEEP"] = "1.2"

        seat = self.seat(concurrency=1)
        applied = []

        def fake_exec():
            # Snapshot what the seat had done when it chose to come back on new code.
            applied.append({"steps": len(self.mock.step_bodies()),
                            "ended": list(self.mock.ended)})
            seat.stop_event.set()

        seat._exec_new_code = fake_exec
        runner = threading.Thread(target=seat.run_forever, daemon=True)
        runner.start()
        try:
            self.assertTrue(self._wait_for(lambda: bool(self.briefs())),
                            "the first turn never started")

            seat.pending_update = lambda: NEW_VERSION
            # The turn is still running: the swap must wait, and the status must say why.
            self.assertTrue(self._wait_for(lambda: self._status_field("update_pending") == NEW_VERSION),
                            "the pending update was never recorded")
            self.assertFalse(self.mock.step_bodies(), "the turn finished before the check")
            self.assertEqual(applied, [], "the update was applied under a live run")

            self.assertTrue(self._wait_for(lambda: bool(applied)),
                            "the seat never came back after the run ended")
        finally:
            seat.stop_event.set()
            seat.cancel_workers()
            runner.join(timeout=10)

        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0]["steps"], 1, "the run's turn finished before the swap")
        self.assertIn(first["id"], applied[0]["ended"], "the run ended before the swap")
        self.assertEqual(len(self.mock.step_bodies()), 1,
                         "a new run was claimed while an update was pending")

    def test_an_idle_update_replaces_the_process_in_place_instead_of_exiting(self):
        seat = self.seat(concurrency=1)
        seat.pending_update = lambda: NEW_VERSION
        seen = {}

        def fake_exec():
            status = supervisor_status(self.home)
            seen["state"] = status.get("state")
            seat.stop_event.set()

        seat._exec_new_code = fake_exec
        seat.run_forever(once=False)

        self.assertEqual(seen.get("state"), "restarting",
                         "the status says the seat is coming back, not that it stopped")
        self.assertEqual(seat.status.data.get("state"), "stopped",
                         "the loop only ends here because the stand-in exec returned")

    def test_once_never_restarts_and_says_so_on_the_next_start(self):
        self.mock.queue_session("One turn, then leave")
        self.answers("Done.")
        seat = self.seat(concurrency=1)
        seat.pending_update = lambda: NEW_VERSION
        calls = []
        seat._exec_new_code = lambda: calls.append(1)

        code = seat.run_forever(once=True)

        self.assertEqual(code, 0)
        self.assertEqual(calls, [], "--once drives one claim and exits; the next start is new code")

    def _wait_for(self, predicate, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return False

    def _status_field(self, key):
        try:
            data = json.loads((self.home / "plugin-data" / "talvan-linked-seat" /
                               "status.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data.get(key)


class AStoppedRunIsNeverHalfDone(SeatCase):
    def test_a_run_that_loses_its_turn_to_a_stop_ends_failed_with_a_plain_reason(self):
        queued = self.mock.queue_session("An ask interrupted by a stop")
        self.answers("never arrives")
        os.environ["TALVAN_FAKE_SLEEP"] = "5"

        seat = self.seat(concurrency=1, turn_timeout_seconds=60)
        runner = threading.Thread(target=seat.run_forever, daemon=True)
        runner.start()
        try:
            deadline = time.time() + 10
            while time.time() < deadline and not self.briefs():
                time.sleep(0.05)
            self.assertTrue(self.briefs(), "the turn never started")

            seat.stop_event.set()      # the seat goes away mid-turn
            seat.cancel_workers()
            runner.join(timeout=10)
        finally:
            seat.stop_event.set()
            seat.cancel_workers()
            runner.join(timeout=10)

        self.assertFalse(runner.is_alive(), "the seat did not stop")
        self.assertEqual(self.mock.step_bodies(), [], "a partial turn was posted as an answer")
        self.assertIn(queued["id"], self.mock.ended)
        reason = (self.mock.ended_bodies[-1] or {}).get("error") or ""
        self.assertIn("stopped before this run", reason)
        self.assertIn("send the ask again", reason)


class TheVersionOnDiskIsTheUpdateSignal(unittest.TestCase):
    def test_the_package_reads_its_own_manifest(self):
        from talvan_linked import __version__, supervisor

        self.assertEqual(supervisor.Seat().installed_version(), __version__)

    def test_the_same_version_is_not_an_update(self):
        from talvan_linked import supervisor

        self.assertEqual(supervisor.Seat().pending_update(), "")

    def test_a_changed_file_is_an_update_even_without_a_version_bump(self):
        from talvan_linked import supervisor

        seat = supervisor.Seat()
        target = Path(supervisor.__file__).parent / "guide.py"
        before = target.stat().st_mtime_ns
        os.utime(target, ns=(before + 1_000_000, before + 1_000_000))
        try:
            self.assertNotEqual(seat.pending_update(), "",
                                "a checkout updated from git was not noticed")
        finally:
            os.utime(target, ns=(before, before))


class DeadSupervisorReadsStopped(unittest.TestCase):
    def test_a_stale_idle_file_reads_stopped_with_the_time_it_last_wrote(self):
        import tempfile
        from unittest.mock import patch

        from talvan_linked import supervisor

        with tempfile.TemporaryDirectory() as home:
            old = os.environ.get("HERMES_HOME")
            os.environ["HERMES_HOME"] = home
            try:
                path = supervisor.status_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({
                    "state": "idle", "pid": 4242,
                    "updated_at": "2026-12-14T06:20:31+00:00",
                }), encoding="utf-8")
                with patch.object(supervisor, "pid_alive", return_value=False):
                    data = supervisor.read_status()
            finally:
                if old is None:
                    os.environ.pop("HERMES_HOME", None)
                else:
                    os.environ["HERMES_HOME"] = old

        self.assertEqual(data["state"], "stopped")
        self.assertEqual(data["stopped_at"], "2026-12-14T06:20:31+00:00")


def supervisor_status(home):
    try:
        return json.loads((home / "plugin-data" / "talvan-linked-seat" /
                           "status.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


if __name__ == "__main__":
    unittest.main()
