"""The seat checks its calls the way Talvan will, before it posts them (ENG-77, the why rule).

`notes.count` is a port of Talvan's `tracker/words.rs`. The expected counts below were produced by
compiling that Rust file and running it on the same text (and on 4,000 generated strings, all equal)
on 2026-12-19, so a drift on either side shows up here.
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
# (sentence, paragraph, identifiers) for each captured report, from the Rust check itself.
RUST_COUNTS = [(35, 128, 8), (34, 182, 5), (32, 117, 4), (29, 187, 3), (28, 76, 3), (24, 95, 3), (45, 111, 4), (22, 88, 7), (50, 136, 8), (22, 113, 0), (24, 62, 3), (28, 260, 11), (24, 132, 2), (35, 184, 5)]

WHY = {"type": "string", "maxLength": 200}
TOOLS = [
    {"name": "tracker_create_issue", "schema": {"properties": {"title": {}, "summary": {}, "why": WHY}}},
    {"name": "tracker_comment_issue", "schema": {"properties": {"issue": {}, "summary": {}, "why": WHY}}},
    {"name": "tracker_get_issue", "schema": {"properties": {"issue": {}}}},
]
WALL = ("I read the issue and found the failing import lives in the sync worker which was changed last week "
        "by the migration on seat/eng-77-x in commit a1b2c3d so I fixed it and also ran the checks.")
CLEAN = "The import is fixed.\n\nTwo checks pass. Nothing needs you."


class CountsMatchTalvan(unittest.TestCase):
    def test_the_captured_reports_count_exactly_as_the_rust_check_does(self):
        corpus = (HERE / "fixtures" / "captured-agent-reports.txt").read_text(encoding="utf-8")
        bodies = [b.strip() for b in corpus.split("\n---\n") if b.strip()]
        self.assertEqual(len(bodies), 14)
        for body, want in zip(bodies, RUST_COUNTS):
            c = notes.count(body)
            self.assertEqual((c["sentence"], c["paragraph"], c["identifiers"]), want)
            said = notes.refusal(body)
            # Talvan checks length first, as `check_summary` does, then the counts.
            self.assertIn("characters" if len(body) > notes.MAX_SUMMARY else f"{want[0]} words", said)

    def test_the_rust_unit_cases_hold(self):
        self.assertEqual(notes.count("Fixed in a1b2c3d on seat/eng-77-x, see #412 and tracker_comment_issue.")["identifiers"], 4)
        self.assertEqual(notes.count("The PR is at https://github.com/x/y and it is and/or done.")["identifiers"], 0)
        self.assertEqual(notes.count("It needs read/write access to the folder.")["identifiers"], 0)
        self.assertEqual(notes.count("The studio has 1000000 bytes free.")["identifiers"], 0)
        self.assertEqual(notes.count("acceded to the request.")["identifiers"], 0)
        c = notes.count("The guard lives in `src/tracker.rs`.")
        self.assertEqual((c["identifiers"], c["sentence"]), (1, 4))
        c = notes.count("See `src/tracker.rs and stop.")
        self.assertEqual((c["identifiers"], c["sentence"]), (1, 4))
        line = "one two three four five six seven eight nine ten eleven twelve thirteen"
        for brk in ("\n", "\r", "\r\n"):
            self.assertIsNone(notes.refusal(f"{line}{brk}{line}."))
        self.assertIsNone(notes.refusal("Moved ENG-77 to review. The check refuses a wall of text; free 20 GB on the Studio before the next run."))


class Preflight(unittest.TestCase):
    def test_a_wall_and_a_missing_why_are_named_per_call(self):
        calls = [{"id": "call_1", "name": "tracker_create_issue", "input": {"title": "x", "summary": WALL}, "why": "File it."},
                 {"id": "call_2", "name": "tracker_comment_issue", "input": {"issue": "ENG-1", "summary": CLEAN}, "why": ""},
                 {"id": "call_3", "name": "tracker_get_issue", "input": {"issue": "ENG-1"}}]
        problems = notes.preflight(calls, TOOLS)
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("call_1 (tracker_create_issue) `summary`", problems[0])
        self.assertIn("2 identifiers", problems[0])
        self.assertIn("call_2 (tracker_comment_issue): add a one-line `why`", problems[1])
        self.assertIn("at most 200 characters", problems[1])

    def test_a_key_in_the_wrong_case_is_named(self):
        call = {"id": "call_2", "name": "tracker_create_issue", "input": {"title": "x", "summary": CLEAN, "Why": "File it."}}
        problems = notes.preflight([call], TOOLS)
        self.assertEqual(problems[0], "call_2 (tracker_create_issue): use `why` instead of `Why`. Talvan refuses fields it doesn't know.")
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
        self.assertTrue(notes.preflight([{"name": "finish", "input": {"summary": "x " * 1100}}]))


class TheBrief(unittest.TestCase):
    def test_the_brief_states_the_numbers_before_the_first_try(self):
        brief = prompt.build_prompt({"session": {"title": "t"}})
        for words in ("25 words a sentence", "60 words a paragraph", "2000 characters", "no identifiers in the prose"):
            self.assertIn(words, brief)

    def test_the_task_is_the_whole_ask_not_the_80_character_title(self):
        ask = "File four issues. " + "Each one needs a done line. " * 300
        brief = prompt.build_prompt({"session": {"title": ask[:80] + "…"}, "task": ask})
        self.assertIn(ask.strip(), brief)

    def test_the_nudge_carries_the_last_answer_and_says_not_to_redo_the_work(self):
        nudge = prompt.preflight_nudge("my answer", ["call_1: no why"])
        self.assertIn("Do not redo the work", nudge)
        self.assertIn("my answer", nudge)
        self.assertIn("- call_1: no why", nudge)
        self.assertIn("as it stands", nudge)

    def test_a_refusal_names_the_next_move_without_blame(self):
        said = notes.refusal("This sentence is " + "word " * 30 + "long.") or ""
        self.assertIn("A note is three parts: one line, a short body", said)
        self.assertIn("25 max", said)
        self.assertIn("Move branch names, commits, checks and paths to `details`.", said)
        long = notes.refusal("x" * (notes.MAX_SUMMARY + 1)) or ""
        self.assertIn("the limit is 2000", long)
        self.assertIn("Move the rest to `details`.", long)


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
