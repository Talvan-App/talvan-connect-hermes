"""The seat checks its calls the way Talvan will, before it posts them (ENG-77, ENG-276, the why rule).

`notes.count` is a port of Talvan's `tracker/words.rs`. The expected counts below are the tuples
pinned by that file's own unit test, so a drift on either side shows up here.
"""

import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from talvan_linked import notes, prompt  # noqa: E402
from test_e2e import SeatCase  # noqa: E402

HERE = Path(__file__).parent
# (sentence, paragraph, characters, repeats) for each captured report, from the Rust check itself.
RUST_COUNTS = [
    (35, 128, 786, 1), (34, 183, 1_987, 1), (32, 118, 1_476, 1), (29, 192, 1_590, 1),
    (28, 76, 1_379, 1), (24, 96, 550, 1), (45, 113, 1_560, 1), (22, 90, 598, 1),
    (50, 136, 1_482, 1), (22, 113, 681, 1), (24, 64, 712, 1), (28, 264, 2_579, 1),
    (24, 132, 791, 1), (35, 187, 1_044, 1),
]

WHY = {"type": "string", "maxLength": 200}
TOOLS = [
    {"name": "tracker_create_issue", "schema": {"properties": {"title": {}, "summary": {}, "why": WHY}}},
    {"name": "tracker_comment_issue", "schema": {"properties": {"issue": {}, "summary": {}, "why": WHY}}},
    {"name": "tracker_get_issue", "schema": {"properties": {"issue": {}}}},
]
# Sixteen 20-word sentences in one paragraph: 320 words, past the fitted 300 (ENG-276).
PART = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty.")
WALL = " ".join([PART] * 16)
CLEAN = "The import is fixed.\n\nTwo checks pass. Nothing needs you."


class CountsMatchTalvan(unittest.TestCase):
    def test_the_captured_reports_pass_and_count_as_the_rust_check_does(self):
        corpus = (HERE / "fixtures" / "captured-agent-reports.txt").read_text(encoding="utf-8")
        bodies = [b.strip() for b in corpus.split("\n---\n") if b.strip()]
        self.assertEqual(len(bodies), 14)
        for body, want in zip(bodies, RUST_COUNTS):
            c = notes.count(body)
            self.assertEqual((c["sentence"], c["paragraph"], c["chars"], c["repeats"]), want)
            self.assertIsNone(notes.refusal(body))

    def test_the_rust_unit_cases_hold(self):
        for empty in ("", "   \n\n  \t ", "\n", "- - -"):
            self.assertIn("empty", notes.refusal(empty) or "", repr(empty))
        line = "one two three four five six seven eight nine ten eleven twelve thirteen"
        for brk in ("\n", "\r", "\r\n"):
            self.assertIsNone(notes.refusal(f"{line}{brk}{line}."))
        self.assertIsNone(notes.refusal("Moved ENG-77 to review. The check refuses a wall of text; free 20 GB on the Studio before the next run."))
        # Identifiers in the prose are allowed: every captured report carries several.
        self.assertIsNone(notes.refusal("Fixed in src/tracker.rs at commit a1b2c3d on seat/eng-77-x, see #412."))
        # A long sentence names its counts; one sentence is "1 time", not "1 times".
        over = " ".join(f"w{i}" for i in range(1, notes.MAX_SENTENCE + 2)) + "."
        said = notes.refusal(over) or ""
        self.assertIn("longest sentence of 61 words", said)
        self.assertIn("one sentence written 1 time (", said)
        # An emoji-only note says nothing; thousands of them are a wall of characters.
        self.assertIn("empty", notes.refusal("👍👍👍") or "")
        many = "👍" * (notes.MAX_SUMMARY + 1)
        self.assertIn("no words and 4001 characters", notes.refusal(many) or "")

    def test_padding_is_refused_and_short_structure_is_not(self):
        padded = "The fix is ready for review. " * 40
        self.assertEqual(notes.count(padded)["repeats"], 40)
        self.assertIn("one sentence written 40 times", notes.refusal(padded) or "")
        self.assertIsNone(notes.refusal("The fix is ready for review. " * notes.MAX_REPEATS))
        self.assertIn("one sentence written 4 times", notes.refusal("The fix is ready for review. " * 4) or "")
        self.assertEqual(notes.count("The fix is ready for review.  tHE FIX is ready for REVIEW. ")["repeats"], 2)
        # A short line closing each section is structure: only a sentence of MIN_REPEAT_WORDS words or
        # more counts as a repeat.
        short = "Checks pass.\n\n" * 4
        self.assertEqual(notes.count(short)["repeats"], 0)
        self.assertIsNone(notes.refusal(short))

    def test_a_note_past_the_length_is_refused_by_its_length(self):
        part = "Note part {i} reports what changed in the stage today. Part {i} says what the reader must do next."
        note = "".join(part.format(i=i) + "\n\n" for i in range(400))
        self.assertGreater(len(note), notes.MAX_SUMMARY)
        c = notes.count(note)
        self.assertEqual(notes.broken(c), ["length"])
        said = notes.refusal(note) or ""
        self.assertIn(f"{len(note)} characters", said)
        self.assertIn("4000 at most", said)


class Preflight(unittest.TestCase):
    def test_a_wall_and_a_missing_why_are_named_per_call(self):
        calls = [{"id": "call_1", "name": "tracker_create_issue", "input": {"title": "x", "summary": WALL}, "why": "File it."},
                 {"id": "call_2", "name": "tracker_comment_issue", "input": {"issue": "ENG-1", "summary": CLEAN}, "why": ""},
                 {"id": "call_3", "name": "tracker_get_issue", "input": {"issue": "ENG-1"}}]
        problems = notes.preflight(calls, TOOLS)
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("call_1 (tracker_create_issue) `summary`", problems[0])
        self.assertIn("300 at most", problems[0])
        self.assertIn("call_2 (tracker_comment_issue): no `why`", problems[1])

    def test_a_key_in_the_wrong_case_is_named(self):
        call = {"id": "call_2", "name": "tracker_create_issue", "input": {"title": "x", "summary": CLEAN, "Why": "File it."}}
        problems = notes.preflight([call], TOOLS)
        self.assertEqual(problems[0], "call_2 (tracker_create_issue): key `Why` should be `why`. Talvan refuses a call with an unknown field.")
        self.assertEqual(len(problems), 2, "and the top-level why is missing too")
        ok = {"id": "call_2", "name": "tracker_create_issue", "input": {"title": "x", "summary": CLEAN, "Why": "File it."}, "why": "File it."}
        self.assertEqual(notes.preflight([ok], TOOLS), problems[:1])
        # An old name the schema leaves out is not a case slip.
        self.assertEqual(notes.preflight([{"name": "tracker_create_issue", "input": {"title": "x", "description": CLEAN}, "why": "File it."}], TOOLS), [])

    def test_clean_calls_and_a_why_inside_the_input_pass(self):
        calls = [{"id": "call_1", "name": "tracker_comment_issue", "input": {"issue": "ENG-1", "summary": CLEAN, "why": "Report."}},
                 {"id": "call_2", "name": "finish", "input": {"summary": CLEAN + "\n<!-- drew_on: a, b -->"}}]
        self.assertEqual(notes.preflight(calls, TOOLS), [])

    def test_the_older_field_names_and_a_batch_update_are_checked(self):
        self.assertTrue(notes.preflight([{"name": "tracker_create_issue", "input": {"description": WALL}}]))
        self.assertTrue(notes.preflight([{"name": "tracker_comment_issue", "input": {"body": WALL}}]))
        self.assertTrue(notes.preflight([{"name": "tracker_update_issues", "input": {"issues": [{"summary": CLEAN}, {"summary": WALL}]}}]))
        self.assertTrue(notes.preflight([{"name": "finish", "input": {"summary": "x " * 2100}}]))

    def test_an_empty_comment_or_finish_is_refused(self):
        said = notes.preflight([{"name": "tracker_comment_issue", "input": {"issue": "ENG-1", "summary": "  ", "why": "Report."}}])
        self.assertTrue(said and "empty" in said[0], said)
        said = notes.preflight([{"name": "finish", "input": {"summary": ""}}])
        self.assertTrue(said and "empty" in said[0], said)
        # Clearing an issue's description is not a note: the server allows it, so nothing is flagged.
        self.assertEqual(notes.preflight([{"name": "tracker_update_issues", "input": {"issues": [{"summary": ""}]}}]), [])


class TheBrief(unittest.TestCase):
    def test_the_brief_states_the_shape_and_not_the_counts(self):
        # ENG-327: the note's shape is in the brief; the counts are Talvan's to refuse with.
        brief = prompt.build_prompt({"session": {"title": "t"}})
        self.assertIn("write its note in three parts", brief)
        for counted in ("60 words a sentence", "300 words a paragraph", "4000 characters",
                        "5 words or more written over 3 times", "empty note"):
            self.assertNotIn(counted, brief)

    def test_the_task_is_the_whole_ask_not_the_80_character_title(self):
        ask = "File four issues. " + "Each one needs a done line. " * 300
        brief = prompt.build_prompt({"session": {"title": ask[:80] + "…"}, "task": ask})
        self.assertIn(ask.strip(), brief)

    def test_the_nudge_carries_the_last_answer_and_says_not_to_redo_the_work(self):
        nudge = prompt.preflight_nudge("my answer", ["call_1: no why"])
        self.assertIn("Do not redo the work", nudge)
        self.assertIn("my answer", nudge)
        self.assertIn("- call_1: no why", nudge)


class SeatAsksBeforePosting(SeatCase):
    def test_a_wall_is_fixed_before_the_step_so_talvan_refuses_nothing(self):
        ask = "File the import bug. " + "Say where it lives and what it breaks. " * 20
        self.mock.queue_session(ask[:80], tools=TOOLS, task=ask)
        wall = ('Filed.\n```talvan\n' + json.dumps({"calls": [{"name": "tracker_create_issue",
                "input": {"title": "Import bug", "summary": WALL}, "why": "File it."}]}) + '\n```')
        fixed = ('Filed.\n```talvan\n' + json.dumps({"calls": [{"name": "tracker_create_issue",
                 "input": {"title": "Import bug", "summary": CLEAN, "details": "seat/eng-77-x a1b2c3d"},
                 "why": "File it."}]}) + '\n```')
        self.answers(wall, fixed, "Filed the import bug.")

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(steps[0]["step"], 1, "the wall never became a step")
        self.assertEqual(steps[0]["calls"][0]["input"]["summary"], CLEAN)
        self.assertIn("Do not redo the work", self.briefs())
        self.assertIn(ask.strip(), self.briefs(), "the brief carried the whole ask")
        events = (self.home / "plugin-data" / "talvan-linked-seat" / "events.jsonl").read_text()
        self.assertIn('"turn.preflight"', events)

    def test_the_last_try_posts_anyway_because_talvan_decides(self):
        self.mock.queue_session("File it", tools=TOOLS)
        wall = ('Filed.\n```talvan\n' + json.dumps({"calls": [{"name": "tracker_create_issue",
                "input": {"title": "Import bug", "summary": WALL}, "why": "File it."}]}) + '\n```')
        self.answers(wall, wall, wall, "Done.")

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(steps[0]["calls"][0]["input"]["summary"], WALL)


if __name__ == "__main__":
    unittest.main()
