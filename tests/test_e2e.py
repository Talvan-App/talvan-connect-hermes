"""End-to-end: the seat against a mock Talvan, driven by a stand-in Hermes turn.

Proves the parts the task names: one long-poll, a heartbeat while thinking, a
normal turn per wake, the answer posted as ``{step, text}``, actions asked for in
``calls`` with a why, the loop continuing while ``done`` is false, re-attach after
a restart, and a refused token parking the seat instead of looping.
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mock_talvan import MockTalvan  # noqa: E402
from talvan_linked import __version__, disk, protocol, supervisor  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402
from talvan_linked.supervisor import Seat  # noqa: E402

HERE = Path(__file__).parent
FAKE = f"{sys.executable} {HERE / 'fake_hermes.py'}"


class SeatCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env_backup = dict(os.environ)
        os.environ["HERMES_HOME"] = str(self.home)
        os.environ["TALVAN_TURN_CMD"] = FAKE
        os.environ["TALVAN_FAKE_LOG"] = str(self.home / "briefs.log")
        os.environ["TALVAN_FAKE_ANSWERS"] = str(self.home / "answers.json")
        os.environ["TALVAN_FAKE_SLEEP"] = "0"
        self.mock = MockTalvan()
        self.base = self.mock.start()
        # Every seat start sweeps old throwaway homes. Keep that sweep out of the real
        # $TMPDIR during tests: a test seat may only touch the temp folders it made (ENG-287).
        self._temp_dirs = disk._temp_dirs
        disk._temp_dirs = lambda: []
        self._cache_dirs = disk.lane_cache_dirs
        disk.lane_cache_dirs = lambda cache_root=None: []

    def tearDown(self):
        disk._temp_dirs = self._temp_dirs
        disk.lane_cache_dirs = self._cache_dirs
        self.mock.stop()
        os.environ.clear()
        os.environ.update(self.env_backup)
        self.tmp.cleanup()

    def seat(self, **overrides) -> Seat:
        values = dict(api_base=self.base, wait_seconds=1, heartbeat_seconds=5,
                      turn_timeout_seconds=60, max_steps_per_wake=6)
        values.update(overrides)
        return Seat(Settings(**values), token=self.mock.token)

    def answers(self, *texts):
        (self.home / "answers.json").write_text(json.dumps(list(texts)), encoding="utf-8")

    def briefs(self) -> str:
        try:
            return (self.home / "briefs.log").read_text(encoding="utf-8")
        except OSError:
            return ""

    def status(self) -> dict:
        path = self.home / "plugin-data" / "talvan-linked-seat" / "status.json"
        return json.loads(path.read_text(encoding="utf-8"))


class OneTextAnswer(SeatCase):
    def test_a_wake_runs_a_turn_and_posts_the_answer_as_the_next_step(self):
        self.mock.queue_session("Fix the failing import in ENG-412",
                                context="You are Fixer.", transcript="Priya: fix ENG-412")
        self.answers("The import fails on a missing header row. Fixed on fix/eng-412.")

        code = self.seat().run_forever(once=True)

        self.assertEqual(code, 0)
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["step"], 1)
        self.assertEqual(steps[0]["calls"], [])
        self.assertIn("missing header row", steps[0]["text"])
        self.assertIn("Fix the failing import in ENG-412", self.briefs())
        self.assertIn("Priya: fix ENG-412", self.briefs())
        self.assertIn("agr_test", self.mock.ended)
        self.assertEqual(self.mock.heartbeats, 0, "a fast turn needs no heartbeat")

    def test_the_seat_reports_it_drove_the_run(self):
        self.mock.queue_session("Say hello")
        self.answers("Hello.")
        seat = self.seat()
        seat.run_forever(once=True)
        status = json.loads((self.home / "plugin-data" / "talvan-linked-seat" / "status.json").read_text())
        self.assertEqual(status["steps"], 1)
        self.assertEqual(status["turns"], 1)
        self.assertTrue(status["last_step_at"])
        self.assertEqual(status["token_source"], "argument")


class CallsThenAnswer(SeatCase):
    def test_a_talvan_action_is_asked_for_with_a_why_and_the_loop_continues(self):
        self.mock.queue_session("Comment on ENG-412 and close it")
        self.answers(
            'I checked the branch.\n```talvan\n'
            '{"calls": [{"name": "tracker_add_comment", "input": {"issue_id": "iss_1", "body": "Header fixed."},'
            ' "why": "Leave the fix where the report is."}]}\n```',
            "Commented on ENG-412. It can be closed now.",
        )

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 2, "the seat must continue while done is false")
        self.assertEqual(steps[0]["step"], 1)
        self.assertEqual(steps[0]["calls"][0]["name"], "tracker_add_comment")
        self.assertEqual(steps[0]["calls"][0]["why"], "Leave the fix where the report is.")
        self.assertEqual(steps[1]["step"], 2)
        self.assertEqual(steps[1]["calls"], [])
        self.assertIn("Commented on ENG-412", steps[1]["text"])
        # The second brief must carry the result Talvan returned.
        self.assertIn("Results of the action", self.briefs())
        self.assertIn("tracker_add_comment", self.briefs())


class HeartbeatVersion(unittest.TestCase):
    def test_the_heartbeat_carries_the_running_seat_version(self):
        mock = MockTalvan()
        base = mock.start()
        try:
            run = mock.queue_session("Which version is running?")
            mock.runs[run["id"]] = mock.queued.pop(0)
            protocol.Client(base, mock.token).heartbeat(run["id"], wait_seconds=0)
            self.assertTrue(mock.heartbeat_bodies)
            body = mock.heartbeat_bodies[-1]
            self.assertEqual(body.get("version"), supervisor.VERSION)
            self.assertEqual(body.get("version"), __version__)
        finally:
            mock.stop()


class HeartbeatWhileThinking(SeatCase):
    def test_the_lease_is_renewed_while_the_turn_thinks(self):
        os.environ["TALVAN_FAKE_SLEEP"] = "2.6"
        self.mock.queue_session("Slow question")
        self.answers("Answered slowly.")
        self.seat(heartbeat_seconds=1).run_forever(once=True)
        self.assertGreaterEqual(self.mock.heartbeats, 2, "heartbeat every interval while working")

    def test_the_heartbeat_says_how_long_and_how_much_work(self):
        # Two tool calls, each naming a file, then a slow answer: the heartbeat a person's page
        # reads should already say "2 calls · 2 files" rather than nothing.
        os.environ["TALVAN_FAKE_TOOLS"] = json.dumps([
            {"name": "read_file", "input": {"path": "crates/a.rs"}},
            {"name": "write_file", "input": {"path": "crates/b.rs"}},
        ])
        os.environ["TALVAN_FAKE_SLEEP"] = "4"
        self.mock.queue_session("Long implementation turn")
        self.answers("Done, both files.")
        self.seat(heartbeat_seconds=1).run_forever(once=True)

        said = [b.get("progress") for b in self.mock.heartbeat_bodies if b.get("progress")]
        self.assertTrue(said, f"a heartbeat carried progress: {self.mock.heartbeat_bodies}")
        self.assertTrue(any(p.get("calls", 0) >= 2 for p in said), said)
        self.assertTrue(any(p.get("files") == 2 for p in said), said)
        self.assertTrue(any(p.get("elapsed_seconds", 0) >= 1 for p in said), said)


class TurnLimitsStopSilenceNotWork(SeatCase):
    def test_a_turn_that_goes_quiet_is_stopped_and_says_why(self):
        os.environ["TALVAN_FAKE_TOOLS"] = json.dumps([{"name": "read_file", "input": {"path": "a.py"}}])
        os.environ["TALVAN_FAKE_SLEEP"] = "5"
        self.mock.queue_session("A model that stopped answering")
        self.answers("never arrives")
        started = time.time()
        self.seat(turn_idle_seconds=1, turn_first_event_seconds=30,
                  heartbeat_seconds=1).run_forever(once=True)
        self.assertLess(time.time() - started, 4.5, "the idle limit, not the sleep, ended it")
        self.assertEqual(self.mock.step_bodies(), [], "nothing was produced to post")
        error = self.mock.ended_bodies[-1].get("error")
        self.assertIn("stopped making progress for 1 minute", error)
        self.assertIn("fresh thread", error, "the person is told what happens next")

    def test_a_turn_that_keeps_talking_is_left_to_finish(self):
        os.environ["TALVAN_FAKE_CHUNKS"] = "6"
        os.environ["TALVAN_FAKE_CHUNK_SLEEP"] = "0.4"
        self.mock.queue_session("A slow but live model")
        self.answers("Six pieces, each within the idle limit.")
        self.seat(turn_idle_seconds=1, turn_first_event_seconds=30).run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["text"], "Six pieces, each within the idle limit.")
        self.assertEqual(self.mock.ended_bodies[-1], {}, "a finished turn ends politely")

    def test_what_a_stopped_turn_produced_is_posted_before_the_error(self):
        os.environ["TALVAN_FAKE_CHUNKS"] = "2"
        os.environ["TALVAN_FAKE_CHUNK_SLEEP"] = "3"
        self.mock.queue_session("Half an answer")
        self.answers("The first half of the reasoning.")
        self.seat(turn_idle_seconds=1, turn_first_event_seconds=30).run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1, "the partial work is not thrown away")
        self.assertTrue(steps[0]["text"])
        self.assertIn("The first half", steps[0]["text"])
        self.assertIn("stopped making progress", steps[0]["text"])
        self.assertIn("Stopped before finishing", steps[0]["text"])

    def test_the_hard_ceiling_still_bounds_a_turn(self):
        os.environ["TALVAN_FAKE_SLEEP"] = "5"
        self.mock.queue_session("A turn past the ceiling")
        self.answers("too late")
        self.seat(turn_timeout_seconds=1, turn_idle_seconds=30,
                  turn_first_event_seconds=30).run_forever(once=True)
        self.assertIn("ceiling", self.mock.ended_bodies[-1].get("error"))


class ReAttach(SeatCase):
    def test_a_restart_re_attaches_to_an_open_run_instead_of_waiting(self):
        self.mock.queue_session("Half-finished work")
        self.mock.queued.clear()
        run = self.mock.open_run()
        self.mock.runs[run["id"]] = run
        self.answers("Picking up where the last process stopped.")

        self.seat().run_forever(once=True)

        self.assertEqual(len(self.mock.step_bodies()), 1)
        self.assertIn("/v1/ai-agent-runtime/runs", self.mock.paths())
        self.assertIn("agr_live", self.mock.ended)


class EmptyAnswer(SeatCase):
    """A turn that says nothing must not become an empty step ("The model gave no answer")."""

    def test_a_turn_with_no_answer_is_asked_again_and_the_second_one_is_posted(self):
        self.mock.queue_session("Keep going with this")
        self.answers("", "The queue drains in the worker; nothing else was left to change.")

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertIn("drains in the worker", steps[0]["text"])
        self.assertIn("empty message", self.briefs(), "the retry must say why it is being asked")

    def test_three_empty_turns_post_one_honest_line_instead_of_a_blank_step(self):
        self.mock.queue_session("Keep going with this")
        self.answers("", "", "")

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertTrue(steps[0]["text"].strip(), "an empty step is what Talvan cannot explain")
        self.assertEqual(steps[0]["calls"], [])


class SourceNegotiation(SeatCase):
    """A gateway update can drop a session source; a turn must not die because of the label."""

    def test_a_refused_source_falls_back_and_the_turn_still_runs(self):
        self.mock.queue_session("Keep going with this")
        self.answers("Done, under a source this gateway accepts.")
        os.environ["TALVAN_FAKE_FAIL_SOURCE"] = "local"
        try:
            self.seat(session_source="local").run_forever(once=True)
        finally:
            os.environ.pop("TALVAN_FAKE_FAIL_SOURCE", None)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertIn("source this gateway accepts", steps[0]["text"])
        briefs = self.briefs()
        self.assertIn("===SOURCE local===", briefs, "the configured source was tried first")
        self.assertIn("===SOURCE cli===", briefs, "then the fallback ran the turn")


class TheOrderTalvanSends(SeatCase):
    """The seat runs the models Talvan names, in the order it names them, and says what it cost."""

    MODELS = [
        {"label": "DeepSeek Flash", "provider": "deepseek", "model": "deepseek-flash",
         "tier": "low", "cost": 1},
        {"label": "Opus", "provider": "anthropic", "model": "claude-opus",
         "tier": "strong", "cost": 3},
    ]

    def setUp(self):
        super().setUp()
        os.environ["TALVAN_FAKE_MODELS"] = str(self.home / "models.log")

    def tried(self) -> list[str]:
        try:
            return [line for line in (self.home / "models.log").read_text().splitlines() if line]
        except OSError:
            return []

    def routes(self, order, why=None, job="routine"):
        return {"plan": "balanced", "job": job, "plan_strong": True, "order": order,
                "why": why, "limit_reached": False}

    def test_a_save_money_job_runs_the_low_cost_model_and_the_step_shows_its_cost(self):
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash"]))
        self.answers("Fixed on fix/eng-412.")

        self.seat().run_forever(once=True)

        self.assertEqual(self.tried(), ["deepseek-flash"])
        step = self.mock.step_bodies()[0]
        self.assertEqual(step["usage"]["model"], "deepseek-flash")
        self.assertEqual(step["usage"]["cost_usd"], 0.02)
        self.assertEqual(step["usage"]["input_tokens"], 120)
        self.assertEqual(step["usage"]["output_tokens"], 40)
        self.assertIsNone(step["route"], "the first model in the order answered: nothing moved")

    def test_a_planning_job_runs_the_strong_model_while_the_switch_is_on(self):
        self.mock.queue_session("Plan the migration", models=self.MODELS,
                                routes=self.routes(["Opus", "DeepSeek Flash"], why="planning",
                                                   job="planning"))
        self.answers("Here is the plan.")

        self.seat().run_forever(once=True)

        self.assertEqual(self.tried(), ["claude-opus"])
        step = self.mock.step_bodies()[0]
        self.assertEqual(step["usage"]["model"], "claude-opus")
        self.assertEqual(step["route"], {"to": "Opus", "why": "planning"})

    def test_a_model_that_fails_moves_to_the_next_one_and_the_step_says_why(self):
        os.environ["TALVAN_FAKE_FAIL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_FAIL_REASON"] = "HTTP 429: rate limit reached"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("Fixed on the strong model.")

        self.seat().run_forever(once=True)

        self.assertEqual(self.tried(), ["deepseek-flash", "claude-opus"])
        step = self.mock.step_bodies()[0]
        self.assertEqual(step["usage"]["model"], "claude-opus")
        self.assertEqual(step["usage"]["cost_usd"], 0.04,
                         "failed model (0.02) and answering model (0.02) are both charged")
        self.assertEqual(step["usage"]["input_tokens"], 240)
        self.assertEqual(step["usage"]["output_tokens"], 80)
        self.assertEqual(step["route"], {"from": "DeepSeek Flash", "to": "Opus",
                                         "reason": "unavailable", "why": "failures", "failed": 1})

    def test_partly_priced_switch_leaves_cost_unknown(self):
        os.environ["TALVAN_FAKE_FAIL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_FAIL_REASON"] = "HTTP 429: rate limit reached"
        os.environ["TALVAN_FAKE_UNPRICED_MODELS"] = "deepseek-flash"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("Fixed on the strong model.")

        self.seat().run_forever(once=True)

        step = self.mock.step_bodies()[0]
        self.assertEqual(step["usage"]["model"], "claude-opus")
        self.assertEqual(step["usage"]["input_tokens"], 240)
        self.assertEqual(step["usage"]["output_tokens"], 80)
        self.assertNotIn("cost_usd", step["usage"],
                         "an unpriced failed attempt makes the step cost unknown")

    def test_a_model_that_goes_quiet_ends_the_run_and_the_thread_is_recorded_dead(self):
        # ENG-128: a thread that stops making progress is dead, not slow. The run ends with a
        # plain reason instead of being handed to another model on a thread that never returns.
        os.environ["TALVAN_FAKE_STALL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_STALL_SLEEP"] = "20"
        os.environ["TALVAN_FAKE_SESSION"] = "thread-dead-1"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("Answered after the quiet one was left.")
        seat = self.seat(turn_first_event_seconds=1, turn_idle_seconds=1)

        seat.run_forever(once=True)

        self.assertEqual(self.tried(), ["deepseek-flash"],
                         "a stall ends the run; no second model is started on the dead thread")
        step = self.mock.step_bodies()[0]
        self.assertEqual(step["outcome"], "failed")
        self.assertIn("stopped making progress", step["text"])
        self.assertIn("fresh thread", step["text"])
        self.assertNotIn("thread-dead-1", step["text"],
                         "the thread id belongs in the record, not the sentence a person reads")
        self.assertNotIn("deepseek-flash", step["text"], "and so does the model id")
        self.assertEqual(step["route"]["reason"], "stalled")
        self.assertEqual(step["route"]["minutes"], 1)
        self.assertTrue(self.mock.ended, "the run is given back, not left open on the host")

        status = self.status()
        dead = status["dead"]
        self.assertEqual([entry["id"] for entry in dead], ["thread-dead-1"])
        self.assertEqual(dead[0]["reason"], "stalled")
        self.assertEqual(dead[0]["run"], "agr_test")
        self.assertTrue(dead[0]["at"], "a dead thread is recorded with the time it died")
        self.assertIsNone(status["attached"], "the seat is no longer attached to the dead thread")
        self.assertEqual(status["state"], "degraded",
                         "a seat holding a dead thread is degraded, not idle")

    def test_the_next_run_opens_a_fresh_thread_after_a_stall(self):
        # Two wakes on one seat: the first thread stalls and is recorded dead, the second runs
        # on a thread of its own. Nothing reuses the dead id (ENG-128).
        os.environ.pop("TALVAN_FAKE_SESSION", None)
        os.environ["TALVAN_FAKE_SESSION_PREFIX"] = "thread-"
        os.environ["TALVAN_FAKE_STALL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_STALL_SLEEP"] = "20"
        first = self.mock.queue_session("Fix the failing import", models=self.MODELS,
                                        routes=self.routes(["DeepSeek Flash"]))
        second = self.mock.queue_session("Now try the import again", models=self.MODELS,
                                         routes=self.routes(["Opus"]))
        self.answers("never arrives", "Fixed on a fresh thread.")
        seat = self.seat(concurrency=1, turn_first_event_seconds=1, turn_idle_seconds=1)
        runner = threading.Thread(target=seat.run_forever, daemon=True)
        runner.start()
        try:
            deadline = time.time() + 30
            while time.time() < deadline and len(self.mock.step_bodies()) < 2:
                time.sleep(0.05)
        finally:
            seat.stop_event.set()
            seat.cancel_workers()
            runner.join(timeout=15)

        self.assertEqual(self.mock.ended[:2], [first["id"], second["id"]])
        self.assertEqual(self.tried(), ["deepseek-flash", "claude-opus"],
                         "the stalled model was not retried, and the second wake ran fresh")

        status = self.status()
        self.assertEqual([entry["id"] for entry in status["dead"]], ["thread-0"],
                         "the stalled thread stays on the record")
        self.assertEqual(status["attached"], "thread-1",
                         "the next attempt attached to a new thread, never the dead one")

    def test_the_seat_will_not_attach_to_a_thread_it_marked_dead(self):
        # The guard behind "never use a dead thread again": whichever path offers the id, it is
        # refused and the seat opens a fresh thread instead.
        seat = self.seat()
        seat.status.mark_dead("thread-dead-3", run="agr_test", reason="stalled", minutes=2)

        self.assertFalse(seat.status.attach("thread-dead-3"))
        self.assertIsNone(seat.status.data["attached"])
        self.assertTrue(seat.status.attach("thread-other-3"))
        self.assertEqual(seat.status.data["attached"], "thread-other-3")

    def test_a_seat_that_comes_back_from_a_pause_still_reads_degraded(self):
        # ENG-128: the poll loop writes `idle` when a pause ends. That used to overwrite the
        # degraded state while dead threads were still on the record, so the local line and
        # Talvan read quiet; the state is settled from the facts instead.
        seat = self.seat()
        seat.status.mark_dead("thread-dead-4", run="agr_test", reason="stalled", minutes=10)
        seat.status.set(state="paused")
        self.assertEqual(seat.status.data["state"], "paused", "a person's pause is a verdict")

        seat.status.set(state="idle")

        self.assertEqual(seat.status.data["state"], "degraded")
        self.assertIn("thread-dead-4", [e["id"] for e in seat.status.data["dead"]])

    def test_a_refusal_with_a_run_open_still_reads_refused(self):
        # ENG-128: the settle used to check the active run first, so a refused token written
        # while another run was open read `working`, and the verdict was gone for good once
        # that run ended. The verdict wins, before and after the run closes.
        seat = self.seat(concurrency=2)
        seat.status.begin_run("agr_one")

        seat.status.set(state="refused", last_error="Talvan refused this token")

        self.assertEqual(seat.status.data["state"], "refused",
                         "a refusal is not painted over by a run in flight")

        seat.status.end_run("agr_one")

        self.assertEqual(seat.status.data["state"], "refused",
                         "the verdict survives the run it was written beside")
        self.assertEqual(seat.status.data["last_error"], "Talvan refused this token")

    def test_a_stop_with_a_run_open_still_reads_stopped(self):
        # ENG-128: same path for a stop. A stopped seat holding a dead thread must still read
        # stopped, not working while it runs and not degraded once it is quiet.
        seat = self.seat()
        seat.status.mark_dead("thread-dead-5", run="agr_test", reason="stalled", minutes=3)
        seat.status.begin_run("agr_one")

        seat.status.set(state="stopped")

        self.assertEqual(seat.status.data["state"], "stopped",
                         "a stop outranks both the live run and the dead thread")

        seat.status.end_run("agr_one")

        self.assertEqual(seat.status.data["state"], "stopped",
                         "and the stop is still the state after the run is given back")

    def test_one_slot_stalling_does_not_unattach_the_other_slots_thread(self):
        # ENG-128: attached used to be one field every slot wrote and cleared. A stall in one
        # slot now leaves the other run attached to the thread it is on.
        seat = self.seat(concurrency=2)
        seat.status.begin_run("agr_one")
        seat.status.begin_run("agr_two")
        self.assertTrue(seat.status.attach("thread-one", run="agr_one"))
        self.assertTrue(seat.status.attach("thread-two", run="agr_two"))

        seat.status.mark_dead("thread-two", run="agr_two", reason="stalled", minutes=10)
        seat.status.end_run("agr_two")

        self.assertEqual(seat.status.data["attached"], "thread-one",
                         "the running slot keeps its thread")
        self.assertEqual(seat.status.data["state"], "working", "a run is still in flight")
        self.assertFalse(seat.status.attach("thread-two"),
                         "the dead thread is refused even with another slot live")
        self.assertEqual(seat.status.data["attached"], "thread-one")

        seat.status.end_run("agr_one")
        self.assertEqual(seat.status.data["state"], "degraded",
                         "with nothing in flight the dead thread shows")

    def test_when_every_model_fails_the_run_says_which_ones_and_why(self):
        os.environ["TALVAN_FAKE_FAIL_MODELS"] = "deepseek-flash,claude-opus"
        os.environ["TALVAN_FAKE_FAIL_REASON"] = "HTTP 401: invalid api key"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("never arrives")

        self.seat().run_forever(once=True)

        self.assertEqual(self.tried(), ["deepseek-flash", "claude-opus"])
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1, "one step posts the spend and route when every model fails")
        step = steps[0]
        self.assertIn("No model finished", step["text"])
        self.assertIn("DeepSeek Flash stopped (refused the job).", step["text"])
        self.assertIn("Opus stopped (refused the job).", step["text"])
        self.assertEqual(step["outcome"], "failed")
        self.assertEqual(step["usage"]["model"], "claude-opus")
        self.assertEqual(step["usage"]["cost_usd"], 0.04)
        self.assertEqual(step["usage"]["input_tokens"], 240)
        self.assertEqual(step["usage"]["output_tokens"], 80)
        self.assertEqual(step["route"], {"from": "Opus", "reason": "refused"})
        self.assertIn("DeepSeek Flash stopped (refused the job).", step["note"])
        self.assertIn("Opus stopped (refused the job).", step["note"])
        self.assertEqual(self.mock.session["state"], "failed")

    def test_a_hermes_backup_chain_moving_the_model_is_said_not_hidden(self):
        os.environ["TALVAN_FAKE_SERVE_AS"] = "claude-opus"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash"]))
        self.answers("Fixed.")

        self.seat().run_forever(once=True)

        step = self.mock.step_bodies()[0]
        self.assertEqual(step["usage"]["model"], "claude-opus", "the page shows what really ran")
        self.assertEqual(step["route"]["from"], "DeepSeek Flash")
        self.assertEqual(step["route"]["to"], "Opus")

    def test_a_hermes_backup_chain_moving_to_an_unlisted_model_is_reported(self):
        os.environ["TALVAN_FAKE_SERVE_AS"] = "gpt-5-mini"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash"]))
        self.answers("Fixed.")

        self.seat().run_forever(once=True)

        step = self.mock.step_bodies()[0]
        self.assertEqual(step["usage"]["model"], "gpt-5-mini")
        self.assertEqual(step["route"]["from"], "DeepSeek Flash")
        self.assertEqual(step["route"]["to"], "gpt-5-mini")

    def test_a_second_model_giving_empty_answers_does_not_rethrow_the_first_error(self):
        os.environ["TALVAN_FAKE_FAIL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_FAIL_REASON"] = "HTTP 429: rate limit reached"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("", "", "", "")

        self.seat().run_forever(once=True)

        self.assertEqual(self.tried(), ["deepseek-flash", "claude-opus", "claude-opus", "claude-opus"])
        step = self.mock.step_bodies()[0]
        self.assertIn("empty message", step["text"])
        self.assertEqual(step["usage"]["model"], "claude-opus")
        self.assertEqual(step["usage"]["cost_usd"], 0.08,
                         "failed DeepSeek Flash (0.02) and three retries on Opus (0.06) are summed")
        self.assertEqual(step["usage"]["input_tokens"], 480)
        self.assertEqual(step["usage"]["output_tokens"], 160)
        self.assertNotIn("to", step["route"])

    def test_retries_on_the_same_model_add_up_cost_and_tokens(self):
        os.environ["TALVAN_FAKE_COST"] = "0.01"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash"]))
        self.answers("", "```talvan\n{not json}\n```", "Fixed on the third try.")

        self.seat().run_forever(once=True)

        self.assertEqual(self.tried(), ["deepseek-flash", "deepseek-flash", "deepseek-flash"])
        step = self.mock.step_bodies()[0]
        self.assertEqual(step["text"], "Fixed on the third try.")
        self.assertEqual(step["usage"]["model"], "deepseek-flash")
        self.assertEqual(step["usage"]["cost_usd"], 0.03)
        self.assertEqual(step["usage"]["input_tokens"], 360)
        self.assertEqual(step["usage"]["output_tokens"], 120)

    def test_stderr_session_id_does_not_misclassify_model_failure(self):
        os.environ["TALVAN_FAKE_STDERR"] = "Session id: 20261212_074503_4029"
        os.environ["TALVAN_FAKE_FAIL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_FAIL_REASON"] = "the socket closed"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("Fixed on Opus.")

        self.seat().run_forever(once=True)

        step = self.mock.step_bodies()[0]
        self.assertEqual(step["route"]["reason"], "error",
                         "503/402 inside a session id on stderr must not mask the failure")

    def test_ledger_failure_field_takes_precedence_over_stderr_noise(self):
        os.environ["TALVAN_FAKE_STDERR"] = "Session id: 20261212_074503\nHTTP 429: transient"
        os.environ["TALVAN_FAKE_FAIL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_FAIL_REASON"] = "failed"
        os.environ["TALVAN_FAKE_LEDGER_FAILURE"] = "HTTP 402: out of funds"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("Fixed on Opus.")

        self.seat().run_forever(once=True)

        step = self.mock.step_bodies()[0]
        self.assertEqual(step["route"]["reason"], "out_of_credits")

    def test_one_time_limit_bounds_the_whole_step_across_models(self):
        os.environ["TALVAN_FAKE_FAIL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_FAIL_SLEEP"] = "0.8"
        os.environ["TALVAN_FAKE_FAIL_REASON"] = "HTTP 429: rate limit reached"
        os.environ["TALVAN_FAKE_SLEEP"] = "5"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("never arrives")

        started = time.time()
        self.seat(turn_timeout_seconds=2, turn_idle_seconds=30,
                  turn_first_event_seconds=30).run_forever(once=True)
        elapsed = time.time() - started

        self.assertLess(elapsed, 3.5, "the second model shares the step's single time limit")
        self.assertEqual(self.tried(), ["deepseek-flash", "claude-opus"])
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        step = steps[0]
        self.assertIn("No model finished", step["text"])
        self.assertIn("DeepSeek Flash stopped (not available).", step["text"])
        self.assertIn("ceiling", step["text"])
        self.assertEqual(step["outcome"], "failed")
        self.assertEqual(step["usage"]["input_tokens"], 120)
        self.assertNotIn("cost_usd", step["usage"],
                         "Opus was stopped on the time limit with no cost record")
        self.assertNotIn("cost_unknown", step["usage"])
        self.assertEqual(step["route"], {"from": "DeepSeek Flash", "reason": "unavailable"})
        self.assertEqual(self.mock.session["state"], "failed")

    def test_time_limit_before_next_model_starts_keeps_prior_cost(self):
        from unittest import mock
        from talvan_linked.hermes_turn import TurnError

        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        calls = []

        def fake_run_turn(*_args, model=None, **_kwargs):
            calls.append(model)
            time.sleep(0.05)
            raise TurnError(
                "HTTP 429: rate limit reached",
                kind="failed",
                usage={"model": "deepseek-flash", "input_tokens": 120, "output_tokens": 40,
                       "estimated_cost_usd": 0.02, "failed": True},
            )

        with mock.patch("talvan_linked.supervisor.run_turn", side_effect=fake_run_turn):
            self.seat(turn_timeout_seconds=0.01).run_forever(once=True)

        self.assertEqual(calls, ["deepseek-flash"], "the second model never started")
        step = self.mock.step_bodies()[0]
        self.assertEqual(step["usage"]["cost_usd"], 0.02,
                         "a model that never started spent nothing, so prior spend stands")
        self.assertEqual(step["route"], {"from": "DeepSeek Flash", "reason": "unavailable"})

    def test_stopping_a_later_model_keeps_earlier_switches_on_the_step(self):
        os.environ["TALVAN_FAKE_FAIL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_FAIL_SLEEP"] = "0.5"
        os.environ["TALVAN_FAKE_FAIL_REASON"] = "HTTP 429: rate limit reached"
        os.environ["TALVAN_FAKE_CHUNKS"] = "2"
        os.environ["TALVAN_FAKE_CHUNK_SLEEP"] = "3"
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("First half from Opus.")

        self.seat(turn_timeout_seconds=2, turn_idle_seconds=30,
                  turn_first_event_seconds=30).run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertIn("First half", steps[0]["text"])
        self.assertNotIn("cost_usd", steps[0]["usage"],
                         "Opus wrote partial text then hit the time limit with no cost record")
        self.assertNotIn("cost_unknown", steps[0]["usage"])
        self.assertEqual(steps[0]["route"]["from"], "DeepSeek Flash")
        self.assertEqual(steps[0]["route"]["to"], "Opus")
        self.assertEqual(steps[0]["route"]["reason"], "unavailable")

    def test_think_exposes_answer_attributes_and_preserves_switches_on_cancel(self):
        import threading
        from talvan_linked.supervisor import OrderExhausted

        self.mock.queue_session("Direct think", models=self.MODELS,
                                routes=self.routes(["DeepSeek Flash", "Opus"]))
        self.answers("Direct reply.")
        seat = self.seat()
        ctx = self.mock.context_payload()
        turn = seat.think("agr_test", ctx)
        self.assertEqual(turn.text, "Direct reply.")
        self.assertEqual(turn.calls, [])

        # Model 1 fails, then cancel fires while Model 2 is running: earlier switches stay on the error.
        os.environ["TALVAN_FAKE_FAIL_MODELS"] = "deepseek-flash"
        os.environ["TALVAN_FAKE_FAIL_REASON"] = "HTTP 402: insufficient credits"
        os.environ["TALVAN_FAKE_SLEEP"] = "5"
        cancel = threading.Event()

        class _FakeHB:
            cancel_event = cancel
            def set_progress(self, _):
                pass

        def _trip_cancel():
            deadline = time.time() + 5
            while time.time() < deadline:
                if len(self.tried()) >= 3:  # 1 from direct reply + 1 failed + 1 started Opus
                    cancel.set()
                    return
                time.sleep(0.05)

        t = threading.Thread(target=_trip_cancel, daemon=True)
        t.start()
        with self.assertRaises(OrderExhausted) as raised:
            seat.think("agr_test", ctx, heartbeat=_FakeHB())  # type: ignore[arg-type]
        t.join(timeout=2)
        self.assertEqual(raised.exception.report.route["from"], "DeepSeek Flash")
        self.assertEqual(raised.exception.report.route["reason"], "out_of_credits")
        self.assertEqual(raised.exception.report.usage["input_tokens"], 120)
        self.assertNotIn("cost_usd", raised.exception.report.usage,
                         "Opus was cancelled mid-turn with no cost record")
        self.assertNotIn("cost_unknown", raised.exception.report.usage)

    def test_a_server_that_sends_no_order_leaves_the_seat_on_its_own_model(self):
        self.mock.queue_session("Fix the failing import in ENG-412")
        self.answers("Fixed.")

        self.seat(model="seat-model", provider="seat-provider").run_forever(once=True)

        self.assertEqual(self.tried(), ["seat-model"])
        step = self.mock.step_bodies()[0]
        self.assertEqual(step["usage"]["model"], "seat-model", "its cost is still reported")
        self.assertIsNone(step["route"])

    def test_an_order_naming_nothing_in_the_list_is_said_on_the_step(self):
        self.mock.queue_session("Fix the failing import in ENG-412", models=self.MODELS,
                                routes=self.routes(["Ghost"]))
        self.answers("Fixed.")

        self.seat(model="seat-model", provider="seat-provider").run_forever(once=True)

        self.assertEqual(self.tried(), ["seat-model"], "the order named nothing it could run")
        step = self.mock.step_bodies()[0]
        self.assertEqual(step["usage"]["model"], "seat-model")
        self.assertIsNone(step["route"])
        self.assertIn("named no model", step["note"],
                      "a person set an order and it was not run: the step says so")


class RefusedToken(SeatCase):
    def test_a_refused_token_parks_the_seat(self):
        seat = self.seat()
        self.mock.token = "tvr_other"  # the mock now refuses the seat's token
        code = seat.run_forever(once=True)
        self.assertEqual(code, 0)
        status = json.loads((self.home / "plugin-data" / "talvan-linked-seat" / "status.json").read_text())
        self.assertEqual(status["state"], "refused")
        self.assertIn("unauthorized", status["last_error"])


class SingleLongPoll(SeatCase):
    def test_a_second_supervisor_refuses_to_double_poll(self):
        self.mock.queue_session("Only once")
        self.answers("Done.")
        first = self.seat()
        self.assertTrue(first.acquire_lock())
        try:
            second = self.seat()
            self.assertFalse(second.acquire_lock())
        finally:
            first.release_lock()


if __name__ == "__main__":
    unittest.main()
