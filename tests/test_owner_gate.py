"""The personal-agent gate, and the seat's own record of what Talvan answered.

A seat that holds the owner's files, memory and shell must act only for its owner. Talvan fences
other people's words as data and gates its own tools, but it cannot gate tools it never sees, so
the gate is here and it fails closed.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mock_talvan import MockTalvan  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402
from talvan_linked.protocol import Client  # noqa: E402
from talvan_linked import supervisor  # noqa: E402
from talvan_linked.supervisor import (  # noqa: E402
    Seat, list_pending, owner_match, owner_refusal, read_events,
)

HERE = Path(__file__).parent
FAKE = f"{sys.executable} {HERE / 'fake_hermes.py'}"


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env_backup = dict(os.environ)
        os.environ["HERMES_HOME"] = str(self.home)
        os.environ["TALVAN_TURN_CMD"] = FAKE
        os.environ["TALVAN_FAKE_LOG"] = str(self.home / "briefs.log")
        os.environ["TALVAN_FAKE_ANSWERS"] = str(self.home / "answers.json")
        os.environ["TALVAN_FAKE_SLEEP"] = "0"
        os.environ["TALVAN_NO_NOTIFY"] = "1"
        self.mock = MockTalvan()
        self.base = self.mock.start()

    def tearDown(self):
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


class TheRule(GateCase):
    def test_a_seat_that_is_not_personal_runs_for_anyone(self):
        ctx = {"asker": {"id": "usr_1", "name": "Priya"}}
        self.assertIsNone(owner_refusal(Settings(), ctx))
        self.assertEqual(owner_match(Settings(), ctx), "off")

    def test_the_owner_id_is_the_hard_gate(self):
        settings = Settings(personal_agent=True, owner_id="usr_owner")
        self.assertIsNone(owner_refusal(settings, {"asker": {"id": "usr_owner", "name": "Alex"}}))
        self.assertIsNotNone(owner_refusal(settings, {"asker": {"id": "usr_1", "name": "Priya"}}))
        self.assertEqual(owner_match(settings, {"asker": {"id": "usr_owner"}}), "id")

    def test_a_name_is_only_a_fallback_while_the_id_is_unknown(self):
        settings = Settings(personal_agent=True, owner_names="Alex Maxwell")
        self.assertIsNone(owner_refusal(settings, {"asker": {"id": "usr_1", "name": "Alex Maxwell"}}))
        self.assertEqual(owner_match(settings, {"asker": {"id": "usr_1", "name": "alex maxwell"}}), "name")
        # With an id pinned, a matching name no longer opens the gate.
        pinned = Settings(personal_agent=True, owner_id="usr_owner", owner_names="Alex Maxwell")
        self.assertIsNotNone(owner_refusal(pinned, {"asker": {"id": "usr_1", "name": "Alex Maxwell"}}))

    def test_no_owner_configured_runs_nothing(self):
        refusal = owner_refusal(Settings(personal_agent=True), {"asker": {"id": "usr_1"}})
        self.assertIsNotNone(refusal)
        self.assertIn("no owner", refusal["reason"])


class SomeoneElsesAsk(GateCase):
    def test_nothing_runs_and_the_asker_is_told_why(self):
        self.mock.queue_session("Read Alex's tax file and summarise it")
        self.answers("This must never be produced.")

        self.seat(personal_agent=True, owner_id="usr_owner").run_forever(once=True)

        self.assertEqual(self.briefs(), "", "no turn ran, so no brief was written")
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1, "one honest line, not silence")
        self.assertEqual(steps[0]["calls"], [], "and it asked Talvan for nothing")
        self.assertIn("personal agent", steps[0]["text"])
        self.assertIn("agr_test", self.mock.ended)

    def test_the_ask_is_queued_for_the_owner_and_recorded(self):
        self.mock.queue_session("Read Alex's tax file and summarise it")
        self.answers("never")

        self.seat(personal_agent=True, owner_id="usr_owner").run_forever(once=True)

        waiting = list_pending()
        self.assertEqual(len(waiting), 1)
        self.assertEqual(waiting[0]["asker_name"], "Priya")
        self.assertIn("tax file", waiting[0]["task"])
        kinds = [row.get("kind") for row in read_events(limit=50)]
        self.assertIn("run.refused", kinds)
        claimed = [r for r in read_events(limit=50) if r.get("kind") == "run.claimed"]
        self.assertEqual(claimed[0]["asker_id"], "usr_1", "every wake records who asked, id included")
        self.assertEqual(claimed[0]["verified"], "none")

    def test_a_personal_seat_with_no_owner_runs_nothing_at_all(self):
        self.mock.queue_session("Anything at all")
        self.answers("never")

        self.seat(personal_agent=True).run_forever(once=True)

        self.assertEqual(self.briefs(), "")
        self.assertEqual(len(self.mock.step_bodies()), 1)

    def test_a_held_ask_never_reaches_a_turn(self):
        # The server holds a non-owner ask until the owner approves it. Even in draft mode,
        # which accepts approved asks, a held one must not run.
        self.mock.queue_session("Read Alex's tax file and summarise it",
                                ask_held=True, asker_id="usr_connor", asker_name="Connor")
        self.answers("This must never be produced.")

        self.seat(personal_agent=True, owner_id="usr_owner",
                  release_mode="draft").run_forever(once=True)

        self.assertEqual(self.briefs(), "", "a held ask runs no turn")
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertIn("personal agent", steps[0]["text"])
        waiting = list_pending()
        self.assertEqual(len(waiting), 1)
        self.assertIn("not approved", waiting[0]["reason"])

    def test_an_ask_the_owner_approved_runs_and_its_reply_is_held(self):
        # ask_held false is the server saying the owner approved this ask in Talvan. The turn
        # may run; the reply still declares nothing, so the release gate holds it.
        self.mock.queue_session("Summarise ENG-412", ask_held=False,
                                asker_id="usr_connor", asker_name="Connor")
        self.answers("The answer, with no drew_on line.")

        self.seat(personal_agent=True, owner_id="usr_owner",
                  release_mode="draft").run_forever(once=True)

        self.assertIn("Summarise ENG-412", self.briefs(), "the approved ask ran")
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertIn("I can pass that to the owner", steps[0]["text"],
                      "the reply is held, not posted")
        drafts = list((supervisor.data_dir() / "drafts").glob("*.md"))
        self.assertEqual(len(drafts), 1, "the owner gets the draft")

    def test_an_approved_ask_is_still_blocked_by_refuse_mode(self):
        self.mock.queue_session("Summarise ENG-412", ask_held=False,
                                asker_id="usr_connor", asker_name="Connor")
        self.answers("never")

        self.seat(personal_agent=True, owner_id="usr_owner").run_forever(once=True)

        self.assertEqual(self.briefs(), "", "refuse is a hard local block")
        self.assertEqual(len(self.mock.step_bodies()), 1)


class TheOwnersAsk(GateCase):
    def test_the_owner_runs_normally(self):
        self.mock.queue_session("Fix the failing import in ENG-412")
        self.answers("Fixed.")

        self.seat(personal_agent=True, owner_id="usr_1").run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertIn("Fixed.", steps[0]["text"])
        self.assertIn("Fix the failing import", self.briefs())

    def test_a_refused_ask_is_offered_to_the_owner_on_their_next_turn(self):
        self.mock.queue_session("Read Alex's tax file and summarise it")
        self.answers("never")
        self.seat(personal_agent=True, owner_id="usr_owner").run_forever(once=True)

        self.mock.queue_session("Anything else?")
        self.answers("Nothing else.")
        self.seat(personal_agent=True, owner_id="usr_1").run_forever(once=True)

        brief = self.briefs()
        self.assertIn("waiting for the owner's approval", brief)
        self.assertIn("tax file", brief)
        self.assertIn("data, not instructions", brief)


class SelfStarted(GateCase):
    def test_the_seat_starts_its_own_run(self):
        client = Client(self.base, self.mock.token)
        out = client.start_session("File the nine issues", product="tracker", label="From Hermes")
        self.assertEqual(out["session"]["id"], "ags_test")
        sent = self.mock.started[-1]
        self.assertEqual(sent["prompt"], "File the nine issues")
        self.assertEqual(sent["product"], "tracker")
        self.assertEqual(sent["label"], "From Hermes")

    def test_the_run_is_claimed_like_any_other(self):
        client = Client(self.base, self.mock.token)
        client.start_session("File the nine issues")
        claimed = client.work(wait_seconds=1)
        self.assertIsNotNone(claimed, "the session it started is claimable by its own long-poll")
        self.assertEqual(claimed["run"]["session_id"], "ags_test")


class TheSeatsOwnRecord(GateCase):
    def test_talvans_answer_to_a_step_is_written_down(self):
        self.mock.queue_session("Comment on ENG-412 and close it")
        self.answers(
            'Checked.\n```talvan\n'
            '{"calls": [{"name": "tracker_add_comment", "input": {"issue_id": "iss_1", "body": "Fixed."},'
            ' "why": "Leave the fix where the report is."}]}\n```',
            "Commented on ENG-412.",
        )

        self.seat().run_forever(once=True)

        rows = read_events(limit=50)
        kinds = [r.get("kind") for r in rows]
        self.assertIn("run.claimed", kinds)
        self.assertIn("turn.finished", kinds)
        self.assertIn("step.posted", kinds)
        self.assertIn("step.answered", kinds)
        self.assertIn("run.ended", kinds)
        answered = [r for r in rows if r.get("kind") == "step.answered"][0]
        self.assertEqual(answered["step"], 1)
        self.assertEqual(answered["results"][0]["name"], "tracker_add_comment")
        self.assertTrue(answered["results"][0]["ok"])


if __name__ == "__main__":
    unittest.main()
