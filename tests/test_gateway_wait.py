"""A turn that meets a restarting Hermes gateway waits for it, then answers (ENG-294).

On 30 December the Hermes gateway was draining for an update. The seat claimed three review
rounds, each turn died in four seconds with `Gateway draining: update_paused`, and each round was
spent with no verdict. The gateway error is not a model failure: the seat now waits with its
heartbeat keeping the lease, shows `waiting for the gateway` in its status, and tries the same
turn again once the gateway is back.
"""

import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tests.test_e2e import SeatCase  # noqa: E402
from talvan_linked import guide, supervisor  # noqa: E402
from talvan_linked.hermes_turn import gateway_unavailable  # noqa: E402


class GatewayErrorsAreNotModelFailures(unittest.TestCase):
    def test_the_errors_hermes_gives_while_the_gateway_restarts_are_waited_out(self):
        for said in [
            "the Hermes turn failed: Gateway draining: update_paused",
            "the Hermes turn failed: Gateway draining: restart_wait",
            "the Hermes turn failed: Gateway starting: deadline",
            "the Hermes turn failed: Gateway connection failed; no local fallback",
            "the Hermes turn failed: Gateway connection timed out; no local fallback",
            "the Hermes turn failed: Gateway could not start: the owner exited",
            "the Hermes turn failed: Gateway inaccessible: control_timeout",
            "the Hermes turn failed: Gateway bootstrap timed out",
        ]:
            self.assertTrue(gateway_unavailable(said), said)

    def test_model_and_other_errors_are_not_gateway_restarts(self):
        for said in [
            "the Hermes turn failed: HTTP 429: rate limit reached",
            "the Hermes turn failed: the model could not answer this turn: usage limit",
            "the Hermes turn failed: Gateway does not support source 'local'",
            "the Hermes turn failed: Gateway disconnected; turn outcome is unknown",
        ]:
            self.assertFalse(gateway_unavailable(said), said)


class WaitingStatus(SeatCase):
    def test_status_says_waiting_for_the_gateway_and_then_working_again(self):
        seat = self.seat()
        seat.status.begin_run("agr_wait", session="ags_wait", task="Review round 2 of 3")
        seat.status.waiting_gateway("agr_wait", True, "Gateway draining: update_paused")

        status = seat.status.data
        self.assertEqual(status["state"], "waiting for the gateway")
        self.assertEqual(seat.status.active_runs()[0]["waiting"], "the gateway")
        text = "\n".join(guide.status_lines(
            version=supervisor.VERSION, status=status, alive=True, settings=seat.settings))
        self.assertIn("Running — waiting for the gateway on “Review round 2 of 3”.", text)

        seat.status.waiting_gateway("agr_wait", False)
        self.assertEqual(seat.status.data["state"], "working")
        self.assertIsNone(seat.status.active_runs()[0]["waiting"])
        seat.status.end_run("agr_wait")
        self.assertEqual(seat.status.data["state"], "idle")

    def test_a_working_run_beside_a_waiting_one_keeps_the_seat_reading_working(self):
        seat = self.seat()
        seat.status.begin_run("agr_wait")
        seat.status.begin_run("agr_work")
        seat.status.waiting_gateway("agr_wait", True, "Gateway draining: update_paused")
        self.assertEqual(seat.status.data["state"], "working",
                         "one run still answering keeps the seat at work")
        entries = {row["run"]: row for row in seat.status.active_runs()}
        self.assertEqual(entries["agr_wait"]["state"], "waiting for the gateway")
        self.assertEqual(entries["agr_work"]["state"], "working")
        seat.status.end_run("agr_work")
        self.assertEqual(seat.status.data["state"], "waiting for the gateway")
        seat.status.end_run("agr_wait")
        self.assertEqual(seat.status.data["state"], "idle")


class GatewayRestartsDuringTurn(SeatCase):
    REVIEW = {
        "kind": "tracker_issue",
        "issue_id": "iss_1",
        "label": "ENG-294",
        "hand_on_report": "ags_reported",
        "hand_on_round": "1",
        "reported_agent": "agt_builder",
        "review_round": "1",
        "delegation_depth": "0",
    }

    def setUp(self):
        super().setUp()
        self.old_retry = (supervisor.GATEWAY_RETRY_SECONDS, supervisor.GATEWAY_RETRY_MAX)
        supervisor.GATEWAY_RETRY_SECONDS = 0.6
        supervisor.GATEWAY_RETRY_MAX = 0.9

    def tearDown(self):
        supervisor.GATEWAY_RETRY_SECONDS, supervisor.GATEWAY_RETRY_MAX = self.old_retry
        super().tearDown()

    def test_a_review_round_waits_for_the_gateway_and_is_answered_after_the_restart(self):
        os.environ["TALVAN_FAKE_GATEWAY_BUSY"] = "2"
        self.mock.queue_session(
            "Review round 1 of 3",
            transcript="Read the work, then call tracker_review_verdict once.",
            tools=[{"name": "tracker_review_verdict"}],
            origin=dict(self.REVIEW),
        )
        self.answers(
            "Checked the branch; everything holds.\n```talvan\n"
            '{"calls": [{"name": "tracker_review_verdict", '
            '"input": {"verdict": "approve"}, "why": "The work passes review."}]}\n```'
        )

        seat = self.seat(turn_timeout_seconds=30, heartbeat_seconds=1)
        runner = threading.Thread(target=seat.run_forever, kwargs={"once": True}, daemon=True)
        runner.start()
        seen = {}
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                seen = self.status()
            except OSError:
                seen = {}
            if seen.get("state") == "waiting for the gateway" or not runner.is_alive():
                break
            time.sleep(0.02)
        runner.join(timeout=15)
        self.assertFalse(runner.is_alive(), "the seat did not finish")

        self.assertEqual(seen.get("state"), "waiting for the gateway",
                         "the seat status never said it was waiting for the gateway")
        self.assertTrue(seen.get("active"), "the waiting run is still listed")
        self.assertEqual(seen["active"][0].get("waiting"), "the gateway")
        self.assertGreaterEqual(self.mock.heartbeats, 1,
                                "the lease was renewed while the turn waited")

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1, "the round is answered once, by the turn after the wait")
        self.assertEqual(steps[0]["step"], 1)
        self.assertIn("Checked the branch", steps[0]["text"])
        self.assertEqual(steps[0]["calls"][0]["name"], "tracker_review_verdict")
        self.assertEqual(self.mock.session["state"], "done")
        self.assertNotIn("error", self.mock.ended_bodies[-1] or {},
                         "a waited-out restart is not a failed turn")

        events = (self.home / "plugin-data" / "talvan-linked-seat" / "events.jsonl").read_text(
            encoding="utf-8")
        self.assertIn('"gateway.waiting"', events)
        self.assertIn('"gateway.ready"', events)
        self.assertEqual(self.status()["state"], "idle")

    def test_the_wait_does_not_spend_a_model_attempt_or_move_down_the_order(self):
        from tests.test_e2e import TheOrderTalvanSends

        os.environ["TALVAN_FAKE_MODELS"] = str(self.home / "models.log")
        os.environ["TALVAN_FAKE_GATEWAY_BUSY"] = "1"
        supervisor.GATEWAY_RETRY_SECONDS = supervisor.GATEWAY_RETRY_MAX = 0.2
        self.mock.queue_session(
            "Fix ENG-294",
            models=TheOrderTalvanSends.MODELS,
            routes={"plan": "balanced", "job": "routine", "plan_strong": True,
                    "order": ["DeepSeek Flash", "Opus"], "why": None, "limit_reached": False},
        )
        self.answers("Fixed on the first model.")

        self.seat(turn_timeout_seconds=30).run_forever(once=True)

        tried = (self.home / "models.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(tried, ["deepseek-flash", "deepseek-flash"],
                         "the same model is tried again, not the next one in the order")
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["usage"]["model"], "deepseek-flash")
        self.assertIsNone(steps[0]["route"], "no model was left, so the step reports no switch")
        self.assertNotEqual(self.mock.session["state"], "failed")

    def test_a_gateway_that_never_returns_ends_on_the_ceiling_without_a_model_error(self):
        os.environ["TALVAN_FAKE_GATEWAY_BUSY"] = "99"
        supervisor.GATEWAY_RETRY_SECONDS = supervisor.GATEWAY_RETRY_MAX = 0.1
        self.mock.queue_session("Review round 1 of 3", origin=dict(self.REVIEW))
        self.answers("never arrives")

        self.seat(turn_timeout_seconds=1).run_forever(once=True)

        self.assertEqual(self.mock.step_bodies(), [],
                         "nothing is posted as an answer to a turn that never reached a model")
        self.assertEqual(self.mock.session["state"], "failed")
        ended = self.mock.ended_bodies[-1]
        self.assertIn("ceiling", ended.get("error", ""))
        self.assertIn("waiting for the Hermes gateway", ended.get("error", ""))
        self.assertNotIn("model_error", ended,
                         "the gateway being down is not a model failure")


if __name__ == "__main__":
    unittest.main()
