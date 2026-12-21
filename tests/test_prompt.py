"""Pure tests for the turn brief and the answer parser."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked.prompt import AnswerError, build_prompt, parse_answer  # noqa: E402


CALLS = """The import fails because `parser.rs` never reads the header row.

```talvan
{"calls": [
  {"name": "tracker_add_comment", "input": {"issue_id": "iss_1", "body": "Header row missing."},
   "why": "Leave the fix where the report is."},
  {"name": "tracker_get_issue", "input": {"issue_id": "iss_1"}}
]}
```
"""


class ParseAnswer(unittest.TestCase):
    def test_a_plain_answer_has_no_calls(self):
        answer = parse_answer("All done. The import passes on branch fix/eng-412.")
        self.assertEqual(answer.calls, [])
        self.assertIn("branch", answer.text)

    def test_a_talvan_block_becomes_calls_and_leaves_the_text(self):
        answer = parse_answer(CALLS)
        self.assertEqual(len(answer.calls), 2)
        self.assertEqual(answer.calls[0]["name"], "tracker_add_comment")
        self.assertEqual(answer.calls[0]["why"], "Leave the fix where the report is.")
        self.assertEqual(answer.calls[0]["id"], "call_1")
        self.assertEqual(answer.calls[1]["why"], "")
        self.assertNotIn("```talvan", answer.text)
        self.assertTrue(answer.text.startswith("The import fails"))

    def test_a_json_block_with_calls_is_accepted(self):
        answer = parse_answer('Here you go.\n```json\n{"calls": [{"name": "finish", "input": {"summary": "done"}}]}\n```')
        self.assertEqual(answer.calls[0]["name"], "finish")
        self.assertEqual(answer.text, "Here you go.")

    def test_a_broken_block_is_an_error_not_a_silent_end(self):
        with self.assertRaises(AnswerError):
            parse_answer('Working on it.\n```talvan\n{"calls": [\n```')

    def test_a_nameless_call_is_an_error(self):
        with self.assertRaises(AnswerError):
            parse_answer('```talvan\n{"calls": [{"input": {}}]}\n```')

    def test_a_raw_newline_inside_a_string_is_repaired(self):
        # The model writes a multi-line body straight into the string; the calls are right.
        raw = ('Fixed it.\n```talvan\n{"calls": [{"name": "tracker_comment_issue", '
               '"input": {"issue": "ENG-17", "body": "line one\nline two"}, "why": "say so"}]}\n```')
        answer = parse_answer(raw)
        self.assertEqual(len(answer.calls), 1)
        self.assertEqual(answer.calls[0]["input"]["body"], "line one\nline two")
        self.assertEqual(answer.text, "Fixed it.")

    def test_a_trailing_comma_is_repaired(self):
        answer = parse_answer('Ok.\n```talvan\n{"calls": [{"name": "tracker_get_issue", '
                              '"input": {"issue": "ENG-17"},},]}\n```')
        self.assertEqual(answer.calls[0]["name"], "tracker_get_issue")

    def test_a_string_still_holding_a_trailing_comma_is_left_alone(self):
        answer = parse_answer('```talvan\n{"calls": [{"name": "x", "input": {"body": "a, }"}}]}\n```')
        self.assertEqual(answer.calls[0]["input"]["body"], "a, }")

    def test_calls_are_capped_and_why_is_one_line(self):
        calls = [{"name": "x", "input": {}, "why": "line one\nline two"} for _ in range(20)]
        answer = parse_answer("```talvan\n" + json.dumps({"calls": calls}) + "\n```")
        self.assertEqual(len(answer.calls), 12)
        self.assertEqual(answer.calls[0]["why"], "line one")


class BuildPrompt(unittest.TestCase):
    ctx = {
        "agent": {"name": "Fixer", "handle": "fixer"},
        "asker": {"name": "Priya"},
        "session": {"title": "Fix the failing import in ENG-412", "product": "tracker",
                    "steps": 6, "state_reason": "a mention in Chat"},
        "context": "You are Fixer. Your job: close issues.",
        "system": "Be careful.",
        "transcript": "THE PERSON YOU WORK FOR: fix the import",
        "tools": [{"name": "tracker_add_comment", "description": "Comment.", "schema": {"type": "object"}}],
        "budget": {"unit": "steps", "run_cap": 40, "left": 33},
    }

    def test_the_task_context_and_transcript_are_all_present(self):
        brief = build_prompt(self.ctx)
        for needle in ("Fix the failing import in ENG-412", "You are Fixer", "fix the import",
                       "tracker_add_comment", "33 of 40 steps left", "Priya", "a mention in Chat"):
            self.assertIn(needle, brief)

    def test_steers_and_results_are_carried(self):
        brief = build_prompt(self.ctx, steers=[{"name": "Priya", "text": "actually ENG-413"}],
                             results=[{"call_id": "call_1", "ok": True, "output": {"id": "iss_1"}}])
        self.assertIn("actually ENG-413", brief)
        self.assertIn('"call_1"', brief)

    def test_it_says_a_turn_with_no_calls_ends_the_session(self):
        self.assertIn("no calls ends the session", build_prompt(self.ctx))

    def test_an_issue_note_is_three_parts_and_a_refusal_asks_again(self):
        # ENG-77: the note on an issue is one line, a short body and `details`; the server
        # checks the summary, and the seat passes the identifiers to `details` on the retry.
        brief = build_prompt(self.ctx)
        self.assertIn("has three parts: one line, a short body", brief)
        self.assertIn("`details`", brief)
        self.assertIn("ask once more", brief)
        self.assertNotIn("Plain, short", brief)

    def test_the_brief_states_each_rule_once(self):
        brief = build_prompt(self.ctx)
        self.assertEqual(brief.count("25 words a sentence"), 1)
        self.assertEqual(brief.lower().count("at most 12 calls"), 1)
        self.assertEqual(brief.count("three parts"), 1)
        self.assertNotIn("Rules for that block", brief)
        self.assertNotIn("the note is three parts", brief)

    def test_an_identical_seat_brief_and_system_text_are_carried_once(self):
        brief = build_prompt({"context": "Same rules.", "system": "Same rules."})
        self.assertEqual(brief.count("Same rules."), 1)
        self.assertIn("## Your seat", brief)
        self.assertNotIn("## House rules", brief)

    def test_a_refused_note_comes_back_with_its_counts_and_asks_again(self):
        # ENG-77: the brief says so under the results, so the run posts its note on the retry
        # instead of ending without one.
        for refusal in (
            "A comment is one line, a short body and details. Yours has a longest sentence of 20 "
            "words (25 at most), a longest paragraph of 61 words (60 at most), and 3 identifiers "
            "in the prose (none): put branch names, commits, checks and paths in details.",
            "A note is three parts: one line, a short body, then the rest in details. This one has "
            "a longest sentence of 20 words (25 at most), a longest paragraph of 61 words (60 at "
            "most), and 3 identifiers in the prose (none allowed). Put branch names, commits, "
            "checks and paths in details.",
        ):
            brief = build_prompt(self.ctx, results=[{"call_id": "call_1", "ok": False, "error": refusal}])
            self.assertIn("Talvan refused your note", brief)
            self.assertIn("longest paragraph of 61 words", brief)
            self.assertIn("Make the call again", brief)

    def test_another_failure_is_not_treated_as_a_refused_note(self):
        brief = build_prompt(self.ctx, results=[{"call_id": "call_1", "ok": False,
                                                 "error": 'No issue "ENG-9" you can see.'}])
        self.assertNotIn("Talvan refused your note", brief)

    def test_a_note_that_went_in_is_not_asked_for_again(self):
        brief = build_prompt(self.ctx, results=[{"call_id": "call_1", "ok": True, "output": {"id": "c_1"}}])
        self.assertNotIn("Talvan refused your note", brief)


if __name__ == "__main__":
    unittest.main()
