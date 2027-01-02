"""A turn that meets a restarting Hermes gateway waits for it, then answers (ENG-294).

On 30 December the Hermes gateway was draining for an update. The seat claimed three review
rounds, each turn died in four seconds with `Gateway draining: update_paused`, and each round was
spent with no verdict. The gateway error is not a model failure: the seat now waits with its
heartbeat keeping the lease, shows `waiting for the gateway` in its status, and tries the same
turn again once the gateway is back.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tests.test_e2e import SeatCase  # noqa: E402
from talvan_linked import cli, guide, hermes_turn, supervisor  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402
from talvan_linked.hermes_turn import TurnError, gateway_unavailable  # noqa: E402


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

    def test_waiting_line_still_shows_a_dead_thread(self):
        seat = self.seat()
        seat.status.begin_run("agr_wait", task="Review round 1 of 3")
        seat.status.mark_dead("thread-9", run="agr_old", reason="stalled", minutes=1)
        seat.status.waiting_gateway("agr_wait", True, "Gateway draining: update_paused")
        status = seat.status.data
        self.assertEqual(status["state"], "waiting for the gateway")
        text = "\n".join(guide.status_lines(version=supervisor.VERSION, status=status,
                                            alive=True, settings=seat.settings))
        self.assertIn("waiting for the gateway", text)
        self.assertIn("degraded: 1 stalled thread (thread-9)", text,
                      "a waiting seat still reports threads that stalled")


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
        self.old_fake_env = {name: os.environ.get(name) for name in
                             ("TALVAN_FAKE_GATEWAY_BUSY", "TALVAN_FAKE_MODELS")}

    def tearDown(self):
        supervisor.GATEWAY_RETRY_SECONDS, supervisor.GATEWAY_RETRY_MAX = self.old_retry
        for name, value in self.old_fake_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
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
        self.assertEqual(tried, ["deepseek-flash"],
                         "the refused turn never reached a model, so only the answering turn "
                         "is logged as an attempt")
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

    def test_status_reads_working_while_the_retried_turn_runs(self):
        os.environ["TALVAN_FAKE_GATEWAY_BUSY"] = "1"
        os.environ["TALVAN_FAKE_SLEEP"] = "2.2"
        supervisor.GATEWAY_RETRY_SECONDS = supervisor.GATEWAY_RETRY_MAX = 0.3
        self.mock.queue_session("Fix ENG-294")
        self.answers("Fixed after the restart.")

        seat = self.seat(turn_timeout_seconds=30, heartbeat_seconds=1)
        runner = threading.Thread(target=seat.run_forever, kwargs={"once": True}, daemon=True)
        runner.start()
        states = []
        deadline = time.time() + 10
        while time.time() < deadline and runner.is_alive():
            try:
                states.append(self.status().get("state"))
            except OSError:
                pass
            time.sleep(0.01)
        runner.join(timeout=15)
        self.assertFalse(runner.is_alive(), "the seat did not finish")

        self.assertIn("waiting for the gateway", states)
        first_wait = states.index("waiting for the gateway")
        self.assertIn("working", states[first_wait + 1:],
                      "the status was still waiting while the retried turn ran")
        self.assertEqual(len(self.mock.step_bodies()), 1)
        events = (self.home / "plugin-data" / "talvan-linked-seat" / "events.jsonl").read_text(
            encoding="utf-8")
        ready = [json.loads(line) for line in events.splitlines() if '"gateway.ready"' in line]
        self.assertTrue(ready, "gateway.ready was recorded")
        self.assertLessEqual(ready[0].get("waited_seconds", 99), 1,
                             "the wait stops when the retry starts, not after the turn finishes")

    def test_a_ceiling_after_a_gateway_wait_keeps_the_partial_answer(self):
        os.environ["TALVAN_FAKE_GATEWAY_BUSY"] = "1"
        os.environ["TALVAN_FAKE_CHUNKS"] = "2"
        os.environ["TALVAN_FAKE_CHUNK_SLEEP"] = "3"
        supervisor.GATEWAY_RETRY_SECONDS = supervisor.GATEWAY_RETRY_MAX = 0.1
        self.mock.queue_session("Review round 1 of 3", origin=dict(self.REVIEW))
        self.answers("Half an answer before the ceiling.")

        self.seat(turn_timeout_seconds=1, turn_idle_seconds=30,
                  turn_first_event_seconds=30).run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1,
                         "the partial work from the retried turn is not thrown away")
        self.assertIn("Half an answer", steps[0]["text"])
        self.assertIn("Stopped before finishing", steps[0]["text"])
        ended = self.mock.ended_bodies[-1]
        self.assertIn("ceiling", ended.get("error", ""))
        self.assertIn("waiting for the Hermes gateway", ended.get("error", ""))

    def test_a_gateway_wait_ceiling_does_not_mark_earlier_spend_unknown(self):
        from unittest import mock

        from tests.test_e2e import TheOrderTalvanSends

        self.mock.queue_session(
            "Fix ENG-294",
            models=TheOrderTalvanSends.MODELS,
            routes={"plan": "balanced", "job": "routine", "plan_strong": True,
                    "order": ["DeepSeek Flash", "Opus"], "why": None, "limit_reached": False},
        )
        calls = []

        def fake_run_turn(*_args, model=None, **_kwargs):
            calls.append(model)
            if len(calls) == 1:
                raise TurnError(
                    "the Hermes turn failed: HTTP 429: rate limit reached",
                    kind="failed",
                    usage={"model": "deepseek-flash", "input_tokens": 120,
                           "output_tokens": 40, "estimated_cost_usd": 0.02, "failed": True})
            raise TurnError("the Hermes turn failed: Gateway draining: update_paused",
                            kind="gateway")

        supervisor.GATEWAY_RETRY_SECONDS = supervisor.GATEWAY_RETRY_MAX = 0.1
        with mock.patch("talvan_linked.supervisor.run_turn", side_effect=fake_run_turn):
            self.seat(turn_timeout_seconds=0.8).run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["usage"].get("cost_usd"), 0.02,
                         "the first model's spend stands; the waiting attempt spent nothing")
        self.assertEqual(self.mock.session["state"], "failed")


class GatewayFailureClassification(unittest.TestCase):
    """Only a gateway refusal before any work is waited out; model replies and tool work are not."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env_backup = dict(os.environ)
        stub = self.home / "stub.py"
        stub.write_text(
            "import json, os\n"
            "for event in json.loads(os.environ['TALVAN_STUB_EVENTS']):\n"
            "    print(json.dumps(event), flush=True)\n",
            encoding="utf-8")
        os.environ["TALVAN_TURN_CMD"] = f"{sys.executable} {stub}"

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env_backup)
        self.tmp.cleanup()

    def _run(self, events):
        os.environ["TALVAN_STUB_EVENTS"] = json.dumps(events)
        settings = Settings(turn_timeout_seconds=5, turn_idle_seconds=30,
                            turn_first_event_seconds=30)
        return hermes_turn.run_turn("do the thing", settings, timeout=5)

    def test_a_model_reply_quoting_a_gateway_error_is_not_a_gateway_outage(self):
        with self.assertRaises(TurnError) as caught:
            self._run([
                {"type": "system", "subtype": "init", "session_id": "s1"},
                {"type": "text", "text": "Gateway draining: update_paused"},
                {"type": "result", "session_id": "s1", "exit_code": 1,
                 "text": "Gateway draining: update_paused", "error": ""},
            ])
        self.assertEqual(caught.exception.kind, "failed",
                         "model text is not evidence the gateway is down")
        self.assertFalse(supervisor.Seat._gateway_retryable(caught.exception))

    def test_a_gateway_error_after_a_tool_call_is_not_retried(self):
        with self.assertRaises(TurnError) as caught:
            self._run([
                {"type": "system", "subtype": "init", "session_id": "s1"},
                {"type": "tool_use", "name": "write_file", "input": {"path": "a.py"}},
                {"type": "result", "session_id": "s1", "exit_code": 1, "text": "partial",
                 "error": "Gateway connection failed; no local fallback"},
            ])
        self.assertEqual(caught.exception.kind, "failed",
                         "a turn that already ran a tool must not be replayed")
        self.assertEqual(caught.exception.calls, 1)
        self.assertFalse(supervisor.Seat._gateway_retryable(caught.exception))

    def test_a_refusal_before_any_session_is_still_a_gateway_wait(self):
        with self.assertRaises(TurnError) as caught:
            self._run([{"type": "result", "session_id": "", "exit_code": 1, "text": "",
                        "error": "Gateway draining: update_paused"}])
        self.assertEqual(caught.exception.kind, "gateway")
        self.assertTrue(supervisor.Seat._gateway_retryable(caught.exception))

    def test_a_gateway_error_that_did_any_work_is_not_retryable(self):
        for field, value in (("partial", "half an answer"), ("usage", {"input_tokens": 1}),
                             ("session_id", "s1"), ("calls", 1)):
            exc = TurnError("Gateway draining: update_paused", kind="gateway")
            setattr(exc, field, value)
            self.assertFalse(supervisor.Seat._gateway_retryable(exc), field)


class BootAndFakeCounters(SeatCase):
    def test_a_seat_waiting_for_the_gateway_counts_as_up_after_boot(self):
        from unittest import mock

        status = {"pid": 222, "state": "waiting for the gateway"}
        with mock.patch.object(cli.supervisor, "read_status", return_value=status), \
                mock.patch.object(cli.supervisor, "pid_alive", return_value=True):
            got = cli._seat_after_boot(111, timeout=0.05)
        self.assertTrue(got.get("waiting"), "waiting for the gateway is a live seat")

    def test_concurrent_turns_refuse_exactly_the_configured_number(self):
        fake = Path(__file__).with_name("fake_hermes.py")
        brief = self.home / "brief.md"
        brief.write_text("hi", encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", ""),
               "TALVAN_FAKE_ANSWERS": str(self.home / "answers.json"),
               "TALVAN_FAKE_GATEWAY_BUSY": "2",
               "TALVAN_FAKE_SLEEP": "0"}
        procs = []
        for index in range(6):
            usage = self.home / f"usage-{index}.json"
            procs.append(subprocess.Popen(
                [sys.executable, str(fake), "--query-file", str(brief),
                 "--usage-file", str(usage)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env))
        refused = answered = 0
        for proc in procs:
            out, err = proc.communicate(timeout=20)
            for line in out.splitlines():
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") != "result":
                    continue
                if "Gateway draining" in str(event.get("error") or ""):
                    refused += 1
                elif event.get("text") == "Done.":
                    answered += 1
        self.assertEqual(refused, 2, "the locked counter refuses exactly the configured turns")
        self.assertEqual(answered, 4)


if __name__ == "__main__":
    unittest.main()
