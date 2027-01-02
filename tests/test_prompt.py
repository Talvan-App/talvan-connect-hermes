"""Pure tests for the turn brief and the answer parser."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked.prompt import (  # noqa: E402
    TOOL_SENTENCE_CHARS,
    AnswerError,
    build_prompt,
    parse_answer,
)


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
        # ENG-327: the brief keeps the shape and drops the counts the server itself refuses with.
        brief = build_prompt(self.ctx)
        self.assertIn("write its note in three parts", brief)
        self.assertIn("`details`", brief)
        self.assertIn("ask once more", brief)
        self.assertNotIn("Plain, short", brief)

    def test_the_brief_does_not_repeat_the_note_shape_counts(self):
        # ENG-327: Talvan refuses a note and names its own counts; the brief says the shape only.
        brief = build_prompt(self.ctx)
        for counted in ("words a sentence", "words a paragraph", "4000 characters",
                        "written over 3 times", "empty note"):
            self.assertNotIn(counted, brief)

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


class ToolLine(unittest.TestCase):
    """ENG-327: one line per offered tool, no JSON schema in the brief."""

    tools = [
        {
            "name": "tracker_create_issue",
            "description": ("Creates an issue. Team, status, project and labels go by name or id; the "
                            "team is optional, and status goes to Backlog."),
            "schema": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "summary": {"type": "string"},
                               "labels": {"type": "array"}, "idempotency_key": {"type": "string"}},
                "required": ["title"],
            },
        },
        {"name": "tracker_list_teams", "description": "Teams with their keys and statuses.",
         "schema": {"type": "object", "properties": {}}},
    ]
    ctx = {"session": {"title": "t"}, "tools": tools}

    def block(self, ctx=None):
        brief = build_prompt(ctx or self.ctx)
        start = brief.index("## What you may ask Talvan to do\n")
        end = brief.index("\n\n## How to answer", start)
        return brief[start:end]

    def test_one_line_per_tool_with_args_and_question_marks_for_optional(self):
        lines = self.block().splitlines()
        self.assertEqual(lines[0], "## What you may ask Talvan to do")
        self.assertEqual(lines[2], "tracker_create_issue(title, summary?, labels?, idempotency_key?) — "
                                   "Creates an issue.")
        self.assertEqual(lines[3], "tracker_list_teams() — Teams with their keys and statuses.")
        self.assertEqual(len(lines), 4)

    def test_the_block_is_not_a_json_schema(self):
        block = self.block()
        self.assertNotIn('"input"', block)
        self.assertNotIn('"properties"', block)
        self.assertNotIn('"required"', block)
        self.assertNotIn("```", block)
        for line in block.splitlines()[2:]:
            self.assertIn(" — ", line)

    def test_a_long_sentence_is_cut_to_one_line_and_a_missing_args_schema_still_renders(self):
        long = {"name": "tracker_update_issues", "description": "Changes up to 50 issues at once. " + "x " * 200,
                "schema": {"type": "object", "properties": {"issues": {"type": "array"}},
                           "required": ["issues"]}}
        plain = {"name": "finish", "description": ""}
        ctx = {"session": {"title": "t"}, "tools": [long, plain]}
        lines = self.block(ctx).splitlines()[2:]
        self.assertTrue(lines[0].startswith("tracker_update_issues(issues) — Changes up to 50 issues"))
        self.assertLessEqual(len(lines[0].split(" — ")[1]), TOOL_SENTENCE_CHARS)
        self.assertEqual(lines[1], "finish()")

    def test_nested_object_fields_are_named_inside_braces_and_brackets(self):
        # A nested argument is not guessed blind: its object fields are on the same line.
        nested = [
            {"name": "set_plan", "description": "Writes a plan.",
             "schema": {"type": "object", "required": ["steps"], "properties": {
                 "steps": {"type": "array", "items": {
                     "type": "object", "required": ["text"],
                     "properties": {"text": {"type": "string"}, "done": {"type": "boolean"}}}}}}},
            {"name": "finish", "description": "Ends.",
             "schema": {"type": "object", "required": ["summary"], "properties": {
                 "summary": {"type": "string"},
                 "brief": {"type": "object", "required": ["found", "look_at"], "properties": {
                     "found": {"type": "string"},
                     "look_at": {"type": "object", "required": ["kind"],
                                 "properties": {"kind": {"type": "string"},
                                                "url": {"type": "string"}}}}}}}},
        ]
        lines = self.block({"session": {"title": "t"}, "tools": nested}).splitlines()[2:]
        self.assertEqual(lines[0], "set_plan(steps[{text, done?}]) — Writes a plan.")
        self.assertEqual(lines[1],
                         "finish(summary, brief?{found, look_at{kind, url?}}) — Ends.")

    def test_a_sentence_does_not_end_at_an_abbreviation(self):
        tool = {"name": "tracker_get_issue",
                "description": "Looks up an item, e.g. by id. Returns the record.",
                "schema": {"type": "object", "properties": {"issue": {"type": "string"}},
                           "required": ["issue"]}}
        lines = self.block({"session": {"title": "t"}, "tools": [tool]}).splitlines()[2:]
        self.assertEqual(lines[0], "tracker_get_issue(issue) — Looks up an item, e.g. by id.")

    def test_no_tools_renders_a_plain_none(self):
        self.assertEqual(self.block({"session": {"title": "t"}}).splitlines()[2], "(none)")


class OfferedToolsBrief(unittest.TestCase):
    """ENG-327: a measured seat brief has no schema block and stays under 12,000 characters."""

    fixture = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "fixtures", "offered-tools-eng327.json")

    @classmethod
    def setUpClass(cls):
        with open(cls.fixture, encoding="utf-8") as fh:
            cls.tools = json.load(fh)

    def brief(self, tools):
        return build_prompt({"session": {"title": "ENG-327", "product": "tracker"},
                             "tools": tools})

    def section(self, brief: str) -> str:
        start = brief.index("## What you may ask Talvan to do\n")
        end = brief.index("\n\n## How to answer", start)
        return brief[start:end]

    def test_the_real_offer_is_one_line_each_and_under_4000_characters(self):
        # The 26 tools this seat's own wake carried: the JSON block was 42,722 characters.
        self.assertEqual(len(self.tools), 26)
        block = self.section(self.brief(self.tools))
        self.assertNotIn('"input"', block)
        self.assertNotIn('"properties"', block)
        self.assertNotIn('"required"', block)
        self.assertLessEqual(len(block), 4000, len(block))
        self.assertEqual(len(block.splitlines()) - 2, len(self.tools))

    def test_the_whole_brief_stays_under_12000(self):
        self.assertLessEqual(len(self.brief(self.tools)), 12000)

    def test_the_ten_tool_trimmed_set_is_under_4000_characters(self):
        keep = {"set_plan", "ask", "remember", "say", "finish", "tracker_create_issue",
                "tracker_search_issues", "tracker_comment_issue", "tracker_delegate_issue",
                "tracker_get_issue"}
        tools = [t for t in self.tools if t["name"] in keep]
        self.assertEqual(len(tools), 10)
        self.assertLessEqual(len(self.section(self.brief(tools))), 4000)


if __name__ == "__main__":
    unittest.main()
