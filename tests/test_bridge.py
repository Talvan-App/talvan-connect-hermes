"""The deferred tool bridge (ENG-218): talvan_search and talvan_call inside a seat turn.

The wake used to paste all of Talvan's tool schemas (45 tools, ~70 KB of a 91 KB prompt) and the
turn asked for actions in a fenced JSON block that was posted after the turn ended. These tests
prove the bridge half: the catalogue is no longer in the brief, a tool's schema is loaded on
request from this run's own catalogue, a call posts one step and returns Talvan's result in the
same turn, and a refusal or a missing why is fixed in the turn without spending a step.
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
from talvan_linked import bridge, prompt, tool  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402
from talvan_linked.supervisor import Seat  # noqa: E402

HERE = Path(__file__).parent
FAKE = f"{sys.executable} {HERE / 'fake_bridge_hermes.py'}"


def _big_tools(count: int = 45) -> list[dict]:
    """A catalogue shaped like Talvan's real one: 45 tools with long schemas (~70 KB of JSON)."""
    tools = [dict(t) for t in CATALOGUE]
    for i in range(len(tools), count):
        tools.append({
            "name": f"tracker_tool_{i}",
            "description": ("Do one thing on a Tracker record with a long description that "
                            "explains every field and every rule of the tool, over and over. " * 3),
            "schema": {
                "type": "object",
                "properties": {
                    f"field_{j}": {"type": "string",
                                   "description": f"Field number {j}: " + ("a long explanation. " * 8)}
                    for j in range(12)
                },
                "required": ["field_0"],
                "additionalProperties": False,
            },
        })
    return tools


CATALOGUE = [
    {
        "name": "tracker_get_issue",
        "description": "Read one Tracker issue and its comments: no run and no step.",
        "schema": {"type": "object",
                   "properties": {"issue": {"type": "string"}, "comments": {"type": "integer"}},
                   "required": ["issue"], "additionalProperties": False},
    },
    {
        "name": "tracker_comment_issue",
        "description": "Add a comment to a Tracker issue as the connected person.",
        "schema": {"type": "object",
                   "properties": {"issue": {"type": "string"}, "summary": {"type": "string"},
                                  "details": {"type": "string"}, "why": {"type": "string"},
                                  "idempotency_key": {"type": "string"}},
                   "required": ["issue", "why"], "additionalProperties": False},
    },
    {
        "name": "finish",
        "description": "Ends the session with a short summary of what you did and found.",
        "schema": {"type": "object",
                   "properties": {"summary": {"type": "string"}, "details": {"type": "string"}},
                   "required": ["summary"], "additionalProperties": False},
    },
]

GOOD_COMMENT = {"issue": "ENG-218", "summary": "The bridge is in and the wake is under 15 KB.",
                "why": "Record the result on the issue."}


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env_backup = dict(os.environ)
        os.environ["HERMES_HOME"] = str(self.home)
        self.mock = MockTalvan()
        self.base = self.mock.start()
        os.environ["TALVAN_RUNTIME_TOKEN"] = self.mock.token
        self.run = self.mock.queue_session("Bridge a call", tools=CATALOGUE)
        self.mock.runs[self.run["id"]] = self.mock.queued.pop(0)
        self.bindings = self.home / "plugin-data" / "talvan-linked-seat" / "bindings"

    def tearDown(self):
        self.mock.stop()
        os.environ.clear()
        os.environ.update(self.env_backup)
        self.tmp.cleanup()

    def bind(self, session: str = "sess-1", **overrides) -> dict:
        payload = {
            "run": self.run["id"], "session": "ags_test", "api_base": self.base,
            "token_source": "test", "pid": os.getpid(), "next_step": 1,
            "tools": _big_tools(), "calls": 0, "called": [], "replays": {}, "done": False,
        }
        payload.update(overrides)
        bridge.write_binding(session, payload)
        return payload

    def call(self, args: dict, session: str = "sess-1") -> str:
        return tool.bridge_call_handler(args, session_id=session)


class Search(BridgeCase):
    def test_search_returns_the_schema_from_this_runs_own_catalogue(self):
        self.bind()
        out = tool.bridge_search_handler({"query": "comment issue"}, session_id="sess-1")
        matches = json.loads(out)
        names = [m["name"] for m in matches]
        self.assertIn("tracker_comment_issue", names)
        entry = next(m for m in matches if m["name"] == "tracker_comment_issue")
        self.assertEqual(entry["input"]["required"], ["issue", "why"])
        self.assertTrue(entry["write"])
        self.assertTrue(entry["needs_why"])

    def test_an_exact_name_comes_first(self):
        self.bind()
        matches = bridge.search(_big_tools(), "tracker_get_issue", 5)
        self.assertEqual(matches[0]["name"], "tracker_get_issue")
        self.assertFalse(matches[0]["write"])

    def test_search_never_offers_a_tool_outside_the_binding(self):
        self.bind(tools=[CATALOGUE[0]])
        out = tool.bridge_search_handler({"query": "comment issue"}, session_id="sess-1")
        names = [m["name"] for m in json.loads(out)]
        self.assertEqual(names, ["tracker_get_issue"])
        self.assertNotIn("tracker_comment_issue", names)

    def test_the_limit_is_capped(self):
        self.bind()
        matches = bridge.search(_big_tools(), "tracker", 100)
        self.assertLessEqual(len(matches), bridge.MAX_SEARCH)

    def test_a_wrong_session_is_a_plain_refusal_and_nothing_posts(self):
        self.bind()
        out = tool.bridge_search_handler({"query": "comment"}, session_id="other-session")
        self.assertIn("no live Talvan run binding", out)
        self.assertNotIn("tracker_comment_issue", out)

    def test_two_bindings_claiming_one_session_is_an_ambiguous_refusal(self):
        self.bind()
        # A second file that also claims this Hermes session id (the shape a leaked binding takes).
        data = dict(bridge.read_binding("sess-1"))
        data["run"] = "agr_other"
        (bridge.bindings_dir() / "sess-1-copy.json").write_text(json.dumps(data), encoding="utf-8")
        out = tool.bridge_search_handler({"query": "comment"}, session_id="sess-1")
        self.assertIn("more than one", out)


class InlineResults(BridgeCase):
    def test_a_call_posts_one_step_and_returns_the_result_in_the_same_call(self):
        self.bind()
        out = self.call({"name": "tracker_comment_issue", "input": GOOD_COMMENT,
                         "why": "Record the result on the issue."})
        self.assertIn(tool.UNTRUSTED, out)
        self.assertIn("tracker_comment_issue", out)
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["step"], 1)
        self.assertEqual(steps[0]["text"], "")
        self.assertEqual(steps[0]["calls"][0]["name"], "tracker_comment_issue")
        self.assertEqual(steps[0]["calls"][0]["why"], "Record the result on the issue.")
        self.assertEqual(steps[0]["calls"][0]["id"], "call_1")

    def test_the_next_call_takes_the_next_step(self):
        self.bind()
        self.call({"name": "tracker_get_issue", "input": {"issue": "ENG-218"}})
        self.call({"name": "tracker_get_issue", "input": {"issue": "ENG-219"}})
        self.assertEqual([s["step"] for s in self.mock.step_bodies()], [1, 2])
        binding = bridge.read_binding("sess-1")
        self.assertEqual(binding["next_step"], 3)
        self.assertEqual(binding["calls"], 2)
        self.assertEqual(binding["called"], ["tracker_get_issue", "tracker_get_issue"])

    def test_a_batch_takes_one_step(self):
        self.bind()
        calls = [{"name": "tracker_get_issue", "input": {"issue": "ENG-1"}} for _ in range(12)]
        self.call({"calls": calls})
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1, "12 calls in one talvan_call cost one step")
        self.assertEqual(len(steps[0]["calls"]), 12)

    def test_a_refused_call_comes_back_in_the_result(self):
        self.bind()

        def reflected(run_id, body):
            status, payload = orig(run_id, body)
            payload["results"] = [{"call_id": "call_1", "name": "tracker_comment_issue",
                                   "ok": False, "error": "No issue \"ENG-999\" you can see."}]
            return status, payload

        orig = self.mock.apply_step
        self.mock.apply_step = reflected
        out = self.call({"name": "tracker_comment_issue", "input": GOOD_COMMENT,
                         "why": "Say so on the issue."})
        self.assertIn("No issue", out)
        self.assertIn('"ok": false', out)

    def test_an_approval_proposal_is_returned_inline(self):
        self.bind()

        def proposed(run_id, body):
            status, payload = orig(run_id, body)
            payload["results"] = [{"call_id": "call_1", "name": "tracker_comment_issue", "ok": True,
                                   "output": {"proposed": True,
                                              "note": "A person has to approve this change; you'll see their decision."}}]
            payload["state"] = "waiting_approval"
            payload["done"] = True
            return status, payload

        orig = self.mock.apply_step
        self.mock.apply_step = proposed
        out = self.call({"name": "tracker_comment_issue", "input": GOOD_COMMENT,
                         "why": "Say so on the issue."})
        self.assertIn("proposed", out)
        self.assertIn("waiting_approval", out)
        self.assertTrue(bridge.read_binding("sess-1")["done"])

    def test_a_finish_through_the_bridge_marks_the_binding_done(self):
        self.bind()
        self.call({"name": "finish", "input": {"summary": "Bridge is in."}})
        binding = bridge.read_binding("sess-1")
        self.assertTrue(binding["done"])
        self.assertEqual(binding["state"], "done")


class RefusalsBeforePosting(BridgeCase):
    def test_a_missing_why_is_refused_without_posting(self):
        self.bind()
        out = self.call({"name": "tracker_comment_issue",
                         "input": {"issue": "ENG-218", "summary": "No why here."}})
        self.assertIn("Say in one line why", out)
        self.assertEqual(self.mock.step_bodies(), [])
        self.assertEqual(bridge.read_binding("sess-1")["next_step"], 1)

    def test_a_note_talvan_would_refuse_is_caught_before_posting(self):
        self.bind()
        long_summary = " ".join(["word"] * 70)
        out = self.call({"name": "tracker_comment_issue",
                         "input": {"issue": "ENG-218", "summary": long_summary},
                         "why": "Record the result."})
        self.assertIn("longest sentence", out)
        self.assertEqual(self.mock.step_bodies(), [])
        # Corrected in the same turn: the same call with the note moved into details posts.
        fixed = self.call({"name": "tracker_comment_issue",
                           "input": {"issue": "ENG-218", "summary": "Bridge done and tests pass.",
                                     "details": long_summary},
                           "why": "Record the result."})
        self.assertNotIn("Nothing was sent", fixed)
        self.assertEqual(len(self.mock.step_bodies()), 1)

    def test_an_unknown_tool_is_never_invented(self):
        self.bind()
        out = self.call({"name": "tracker_does_not_exist", "input": {}})
        self.assertIn("no tool named", out)
        self.assertEqual(self.mock.step_bodies(), [])

    def test_a_missing_required_field_is_refused(self):
        self.bind()
        out = self.call({"name": "tracker_get_issue", "input": {}})
        self.assertIn("missing required field `issue`", out)
        self.assertEqual(self.mock.step_bodies(), [])

    def test_an_unknown_field_is_refused(self):
        self.bind()
        out = self.call({"name": "tracker_get_issue", "input": {"issue": "ENG-1", "bogus": 1}})
        self.assertIn("unknown field `bogus`", out)
        self.assertEqual(self.mock.step_bodies(), [])

    def test_more_than_twelve_calls_is_refused(self):
        self.bind()
        calls = [{"name": "tracker_get_issue", "input": {"issue": f"ENG-{i}"}} for i in range(13)]
        out = self.call({"calls": calls})
        self.assertIn("At most 12", out)
        self.assertEqual(self.mock.step_bodies(), [])

    def test_no_binding_posts_nothing(self):
        out = self.call({"name": "tracker_get_issue", "input": {"issue": "ENG-218"}},
                        session="nobody")
        self.assertIn("no live Talvan run binding", out)
        self.assertEqual(self.mock.step_bodies(), [])


class Replay(BridgeCase):
    def test_the_same_idempotency_key_replays_without_posting_twice(self):
        self.bind()
        args = {"name": "tracker_comment_issue",
                "input": dict(GOOD_COMMENT, idempotency_key="key-1"),
                "why": "Record the result on the issue."}
        first = self.call(args)
        second = self.call(args)
        self.assertEqual(len(self.mock.step_bodies()), 1)
        self.assertIn("replayed", second)
        self.assertIn("tracker_comment_issue", first)
        self.assertEqual(bridge.read_binding("sess-1")["next_step"], 2)


class WakeSize(unittest.TestCase):
    CTX = {
        "agent": {"name": "TARS", "handle": "tars"},
        "asker": {"name": "Nathan Maxwell"},
        "session": {"title": "Make the bridge", "product": "tracker", "steps": 2,
                    "asker_relation": "owner"},
        "context": "You are TARS. Your job: as asked.",
        "system": "Be careful. " * 80,
        "transcript": "THE PERSON YOU WORK FOR: " + ("a long history line. " * 300),
        "tools": _big_tools(),
        "budget": {"unit": "steps", "run_cap": 200, "left": 190},
        "task": "ENG-218: make the seat handshake a deferred bridge.",
    }

    def test_the_bridge_wake_is_under_15_kb_and_has_no_catalogue(self):
        brief = prompt.build_prompt(self.CTX, bridge=True, warm=True)
        self.assertLessEqual(len(brief.encode("utf-8")), 15_000)
        self.assertIn("talvan_search", brief)
        self.assertIn("talvan_call", brief)
        self.assertNotIn('"properties"', brief, "no tool schema is pasted into the wake")
        self.assertNotIn("tracker_tool_20", brief)

    def test_a_cold_wake_keeps_the_transcript(self):
        brief = prompt.build_prompt(self.CTX, bridge=True, warm=False)
        self.assertIn("a long history line.", brief)

    def test_a_warm_wake_does_not_re_paste_the_transcript_or_results(self):
        results = [{"call_id": "call_1", "ok": True, "output": {"echo": "x" * 4000}}]
        brief = prompt.build_prompt(self.CTX, bridge=True, warm=True, results=results)
        self.assertNotIn("a long history line.", brief)
        self.assertNotIn("Results of the action", brief)
        cold = prompt.build_prompt(self.CTX, bridge=True, warm=False, results=results)
        self.assertIn("Results of the action", cold)

    def test_the_old_brief_still_carries_the_catalogue_when_the_bridge_is_off(self):
        brief = prompt.build_prompt(self.CTX, bridge=False)
        self.assertIn("tracker_tool_20", brief)
        self.assertIn("```talvan", brief)


class EndToEnd(unittest.TestCase):
    """The seat runs a turn whose fake Hermes calls talvan_call itself, on its session id."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env_backup = dict(os.environ)
        os.environ["HERMES_HOME"] = str(self.home)
        os.environ["TALVAN_TURN_CMD"] = FAKE
        os.environ["TALVAN_FAKE_ANSWERS"] = str(self.home / "answers.json")
        os.environ["TALVAN_FAKE_LOG"] = str(self.home / "briefs.log")
        os.environ["TALVAN_FAKE_SESSION"] = "bridge-sess-1"
        os.environ["TALVAN_BRIDGE_OUT"] = str(self.home / "bridge-out.json")
        self.mock = MockTalvan()
        self.base = self.mock.start()
        os.environ["TALVAN_RUNTIME_TOKEN"] = self.mock.token

    def tearDown(self):
        self.mock.stop()
        os.environ.clear()
        os.environ.update(self.env_backup)
        self.tmp.cleanup()

    def answers(self, *texts):
        (self.home / "answers.json").write_text(json.dumps(list(texts)), encoding="utf-8")

    def seat(self, **overrides) -> Seat:
        values = dict(api_base=self.base, wait_seconds=1, heartbeat_seconds=5,
                      turn_timeout_seconds=60, max_steps_per_wake=6)
        values.update(overrides)
        return Seat(Settings(**values), token=self.mock.token)

    def test_a_call_returns_inline_and_the_answer_posts_on_the_next_step(self):
        self.mock.queue_session("Bridge a call", tools=_big_tools())
        self.answers("Commented on ENG-218 through the bridge.")
        os.environ["TALVAN_BRIDGE_CALL"] = json.dumps({
            "name": "tracker_comment_issue", "input": GOOD_COMMENT,
            "why": "Record the result on the issue."})

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 2, steps)
        self.assertEqual(steps[0]["step"], 1)
        self.assertEqual(steps[0]["text"], "")
        self.assertEqual(steps[0]["calls"][0]["name"], "tracker_comment_issue")
        self.assertEqual(steps[1]["step"], 2)
        self.assertEqual(steps[1]["calls"], [])
        self.assertIn("through the bridge", steps[1]["text"])
        # What the fake turn got back from talvan_call: Talvan's own result, in that same turn.
        got = (self.home / "bridge-out.json").read_text(encoding="utf-8")
        self.assertIn("UNTRUSTED DATA", got)
        self.assertIn("tracker_comment_issue", got)
        self.assertIn("echo", got)
        # The wake no longer carries the catalogue.
        briefs = (self.home / "briefs.log").read_text(encoding="utf-8") \
            if (self.home / "briefs.log").exists() else ""
        self.assertIn("talvan_search", briefs)
        self.assertNotIn("tracker_tool_20", briefs)
        # The binding is removed when the turn ends.
        left = list((self.home / "plugin-data" / "talvan-linked-seat" / "bindings").glob("*.json"))
        self.assertEqual(left, [])

    def test_a_finish_through_the_bridge_ends_the_run_without_a_second_step(self):
        self.mock.queue_session("Close it out", tools=_big_tools())
        self.answers("Done.")
        os.environ["TALVAN_BRIDGE_CALL"] = json.dumps({
            "name": "finish", "input": {"summary": "The bridge is in and the wake is under 15 KB."}})

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1, "the finish call already closed the run")
        self.assertEqual(steps[0]["calls"][0]["name"], "finish")
        self.assertIn("agr_test", self.mock.ended)

    def test_a_wrong_session_is_refused_in_the_subprocess_without_posting(self):
        self.mock.queue_session("No binding for me", tools=_big_tools())
        self.answers("Answered without Talvan.")
        os.environ["TALVAN_BRIDGE_CALL"] = json.dumps({
            "name": "tracker_get_issue", "input": {"issue": "ENG-218"}})
        # A call that uses some other session id must find no binding and post nothing.
        os.environ["TALVAN_FAKE_SESSION"] = "not-a-seat-session"
        os.environ["TALVAN_BRIDGE_SESSION"] = "someone-else"

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        # Only the answer step: the bridge call was refused (no binding for its session).
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["calls"], [])
        got = (self.home / "bridge-out.json").read_text(encoding="utf-8")
        self.assertIn("no live Talvan run binding", got)


if __name__ == "__main__":
    unittest.main()
