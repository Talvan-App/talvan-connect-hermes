"""A bad gateway is a blip, not a state the seat stays in.

Cloudflare answers 502 at the edge every so often while the origin restarts. The
poll loop already retries; what was wrong is that the first failure set the status
to `error` and nothing cleared it, so a healthy seat looked broken until someone
restarted it. These tests pin the recovery and the wording a person sees.
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tests.test_e2e import SeatCase  # noqa: E402
from talvan_linked.protocol import Transient  # noqa: E402
from talvan_linked.supervisor import Status, _error_line  # noqa: E402

CLOUDFLARE_502 = ('{"type":"https://developers.cloudflare.com/support/troubleshooting/'
                  'http-status-codes/cloudflare-5xx-errors/error-502/","title":"Error 502: Bad gateway",'
                  '"status":502,"detail":"The origin web server returned an invalid or incomplete response."}')


class ErrorState(unittest.TestCase):
    def setUp(self):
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

    def test_one_blip_is_counted_but_does_not_paint_the_seat(self):
        self.status.error("Error 502: Bad gateway", threshold=3)
        self.assertEqual(self.status.data["state"], "starting")
        self.assertIsNone(self.status.data["last_error"])
        self.assertEqual(self.status.data["consecutive_errors"], 1)

    def test_three_in_a_row_show_an_error(self):
        for _ in range(3):
            self.status.error("Error 502: Bad gateway", threshold=3)
        self.assertEqual(self.status.data["state"], "error")
        self.assertEqual(self.status.data["last_error"], "Error 502: Bad gateway")

    def test_a_success_clears_an_error_at_once(self):
        self.status.error("Error 502: Bad gateway", threshold=1)
        self.status.clear_error()
        self.assertEqual(self.status.data["state"], "idle")
        self.assertIsNone(self.status.data["last_error"])
        self.assertEqual(self.status.data["consecutive_errors"], 0)

    def test_an_idle_poll_clears_a_sticky_error(self):
        self.status.error("Error 502: Bad gateway", threshold=1)
        self.status.mark_idle()
        self.assertEqual(self.status.data["state"], "idle")
        self.assertIsNone(self.status.data["last_error"])


class ErrorLine(unittest.TestCase):
    def test_a_cloudflare_body_becomes_one_readable_line(self):
        exc = Transient(502, CLOUDFLARE_502)
        self.assertEqual(_error_line(exc), "Error 502: Bad gateway")

    def test_a_socket_error_keeps_its_own_words(self):
        exc = Transient(0, "could not reach Talvan at https://api.talvan.app: timed out")
        self.assertIn("could not reach Talvan", _error_line(exc))


class RecoversFromABadGateway(SeatCase):
    def test_a_single_502_is_retried_and_the_seat_ends_idle(self):
        self.mock.fail_work(502, CLOUDFLARE_502, times=1)
        self.mock.queue_session("Say hello")
        self.answers("Hello.")

        seat = self.seat(wait_seconds=1)
        runner = threading.Thread(target=seat.run_forever, kwargs={"once": False}, daemon=True)
        runner.start()
        try:
            deadline = time.time() + 20
            while time.time() < deadline and len(self.mock.step_bodies()) < 1:
                time.sleep(0.05)
            # The step is posted; let the next empty poll prove the API is back.
            while time.time() < deadline and seat.status.data.get("state") != "idle":
                time.sleep(0.05)
            self.assertEqual(seat.status.data.get("state"), "idle")
            self.assertIsNone(seat.status.data.get("last_error"))
        finally:
            seat.stop_event.set()
            seat.cancel_workers()
            runner.join(timeout=10)

        self.assertEqual(len(self.mock.step_bodies()), 1)
        status = json.loads((self.home / "plugin-data" / "talvan-linked-seat" /
                             "status.json").read_text(encoding="utf-8"))
        self.assertIsNone(status["last_error"], "a recovered 502 must not stay on the status")


if __name__ == "__main__":
    unittest.main()
