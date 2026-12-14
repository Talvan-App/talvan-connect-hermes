"""A stop that lands while a long-poll is in flight.

The poll can still answer with a wake after SIGTERM. A turn started then could
never post its answer (the supervisor that would post it is leaving), so the run
must be given back at once for the next start, not started. Seen 2026-12-14
15:48:54-57 on the live seat: `signal 15`, `claimed agr_…`, `talvan seat
stopped`; the turn ran for nothing and the run sat open until closed by hand.
"""

import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tests.test_e2e import SeatCase  # noqa: E402


class WakeArrivesWhileStopping(SeatCase):
    def test_the_wake_is_put_back_and_no_turn_runs(self):
        queued = self.mock.queue_session("Arrives as the seat stops")
        self.mock.work_gate = threading.Event()
        self.answers("Done.")
        seat = self.seat(concurrency=1)
        runner = threading.Thread(target=seat.run_forever, kwargs={"once": False}, daemon=True)
        runner.start()
        try:
            self.assertTrue(self.mock.work_waiting.wait(timeout=10), "the seat never long-polled")
            seat.stop_event.set()       # the stop lands while the poll is in flight...
            self.mock.work_gate.set()   # ...and the poll answers with a wake anyway
            runner.join(timeout=10)
        finally:
            seat.stop_event.set()
            seat.cancel_workers()
            self.mock.work_gate.set()
            runner.join(timeout=10)
        self.assertFalse(runner.is_alive(), "the seat did not stop")

        self.assertEqual(self.mock.step_bodies(), [], "a turn was started that could never post")
        self.assertEqual(self.mock.ended, [queued["id"]], "the claimed run was not given back")
        reason = (self.mock.ended_bodies[0] or {}).get("error") or ""
        self.assertIn("stopping", reason)
        self.assertFalse((self.home / "briefs.log").exists(), "a brief was written, so a turn ran")


if __name__ == "__main__":
    unittest.main()
