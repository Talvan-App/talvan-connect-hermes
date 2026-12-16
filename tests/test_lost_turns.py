"""ENG-109: a turn that fails on the model, or makes no call while the brief expected one,
ends the run failed with the reason — never as an answered 0-call step.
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
from talvan_linked import prompt as prompt_mod  # noqa: E402
from talvan_linked import thinking  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402
from talvan_linked.supervisor import Seat, read_events  # noqa: E402

HERE = Path(__file__).parent
FAKE = f"{sys.executable} {HERE / 'fake_hermes.py'}"


class ProviderErrorClassifier(unittest.TestCase):
    def test_usage_and_rate_limit_refusals_are_classified(self):
        cases = [
            "You've hit your usage limit for Claude. Your limit will reset at 6:16 AM AEST.",
            "Claude usage limit reached. Your 5-hour usage limit resets at 06:16:41 AEST.",
            "Error code: 429 - {'type': 'error', 'error': {'type': 'rate_limit_error', 'message': 'Too many requests'}}",
            "HTTP 429 Too Many Requests: rate limit exceeded. Try again later.",
            "⚠️ Error: You exceeded your current quota, please check your plan and billing details.",
            "❌ API Error: 529 overloaded_error — Overloaded",
            "Error: insufficient_quota — credit balance is too low to access the API.",
            "All fallback providers failed. Last error: HTTP 429 rate limit reached",
            "Error: authentication_error — invalid_api_key",
            "Error: 503 Service Unavailable — provider returned an error",
            '{"error": {"type": "rate_limit_error", "message": "Too many requests"}}',
            "Sorry, I encountered an error communicating with the model provider (HTTP 429: usage limit).",
            "API error: context window exceeded for this turn.",
            "Error: 429 Too Many Requests. The provider will retry after 30s.",
        ]
        for text in cases:
            with self.subTest(text=text[:60]):
                why = thinking.provider_error(text, calls=0)
                self.assertTrue(why, f"expected provider error for: {text!r}")

    def test_normal_answers_and_turns_with_tool_calls_are_not_misclassified(self):
        self.assertEqual(
            thinking.provider_error(
                "Fixed ENG-109: a turn that hits an HTTP 429 usage limit now fails instead of ending done.",
                calls=0,
            ),
            "",
        )
        self.assertEqual(
            thinking.provider_error("The import fails on a missing header row. Fixed on fix/eng-412.", calls=0),
            "",
        )
        self.assertEqual(
            thinking.provider_error("Session id: 20261212_074503_4029 completed cleanly.", calls=0),
            "",
        )
        self.assertEqual(
            thinking.provider_error("Error: cannot read property 'x' of undefined", calls=0),
            "",
        )
        # A report, a sentence and a subject that merely start with an error word are answers, not
        # refusals: a false positive here kills a healthy run (PR 15, send-back 1).
        for text in (
            "Status: 500 rows imported, 0 failed.",
            "Rate limit: we now allow 500 requests per minute.",
            "Model error handling is now covered by tests.",
        ):
            with self.subTest(text=text):
                self.assertEqual(thinking.provider_error(text, calls=0), "",
                                 "an ordinary answer is not a provider refusal")
        # An answer that names an error and then says how the work went is prose, not a refusal;
        # reading it as one fails a healthy run and drops the text (PR 15, send-back 2).
        for text in (
            "API error: the model returned 500 for one row; the rest imported fine.",
            "Provider error: the fallback retry worked and the run finished.",
            "Model failed: the retry succeeded on the next attempt and all checks pass.",
            "HTTP 503: service unavailable on one probe, then it came back; nothing to fix.",
            "Rate limit reached: the test asserts the retry path covers it.",
            "Provider returned an error: we now show it on the job.",
        ):
            for calls in (0, 1):
                with self.subTest(text=text, calls=calls):
                    self.assertEqual(
                        thinking.provider_error(text, calls=calls), "",
                        "an answer about an error is not a provider refusal",
                    )
        self.assertIn(
            "usage limit",
            thinking.provider_error("You've hit your usage limit for Claude.", calls=2),
            "a turn that used a tool and then hit the limit is still a lost turn",
        )

    def test_ledger_and_stream_error_take_precedence(self):
        self.assertIn(
            "usage limit",
            thinking.provider_error("Done.", calls=3, ledger={"failed": True, "failure": "HTTP 429: usage limit reached"}),
        )
        self.assertIn(
            "overloaded",
            thinking.provider_error("Done.", calls=1, error="HTTP 529: overloaded"),
        )


class BriefExpectedCalls(unittest.TestCase):
    def test_review_job_expects_tracker_review_verdict_until_called(self):
        ctx = {
            "session": {"title": "Review ENG-93", "origin": {"kind": "tracker_issue", "issue_id": "i1", "review_round": "1"}},
            "transcript": "Read the work, then call tracker_review_verdict once.",
            "tools": [{"name": "tracker_review_verdict"}],
        }
        self.assertEqual(prompt_mod.expected_calls(ctx), ["tracker_review_verdict"])
        self.assertEqual(prompt_mod.expected_calls(ctx, {"tracker_review_verdict"}), [])
        ctx_done = dict(ctx, transcript="YOU CALLED tracker_review_verdict({})")
        self.assertEqual(prompt_mod.expected_calls(ctx_done), [])

    def test_brief_file_lists_expected_talvan_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            brief = Path(tmp) / "auto-audit-20261213-0556.md"
            brief.write_text(
                "Step 1: call tracker_delegate_issue twice.\n"
                "Step 2: call tracker_comment_issue on ENG-93 and ENG-108.\n"
                "Step 3: call `finish`.\n",
                encoding="utf-8",
            )
            ctx = {
                "session": {"title": f"Run {brief}", "origin": {"kind": "agent_initiated"}},
                "transcript": f"Read {brief} and carry it out.",
                "tools": [
                    {"name": "tracker_delegate_issue"},
                    {"name": "tracker_comment_issue"},
                    {"name": "finish"},
                ],
            }
            self.assertEqual(
                prompt_mod.expected_calls(ctx),
                ["tracker_delegate_issue", "tracker_comment_issue", "finish"],
            )
            self.assertEqual(
                prompt_mod.expected_calls(ctx, {"tracker_delegate_issue"}),
                ["tracker_comment_issue", "finish"],
            )
            self.assertEqual(
                prompt_mod.expected_calls(ctx, {"tracker_delegate_issue", "tracker_comment_issue", "finish"}),
                [],
            )

    def test_ordinary_markdown_file_without_tool_names_expects_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "notes.md"
            doc.write_text("Please finish reading these notes and reply in prose.\n", encoding="utf-8")
            ctx = {
                "session": {"title": f"Summarize {doc}", "origin": {"kind": "tracker_issue"}},
                "transcript": f"Read {doc} and summarize.",
                "tools": [{"name": "finish"}],
            }
            self.assertEqual(prompt_mod.expected_calls(ctx), [])


class LostTurnEndToEnd(unittest.TestCase):
    MODELS = [
        {"label": "DeepSeek Flash", "provider": "deepseek", "model": "deepseek-flash",
         "tier": "low", "cost": 1},
        {"label": "Opus", "provider": "anthropic", "model": "claude-opus",
         "tier": "strong", "cost": 3},
    ]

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

    def test_provider_refusal_ends_run_failed_with_reason_and_posts_no_answer(self):
        os.environ["TALVAN_FAKE_NO_LEDGER"] = "1"
        self.mock.queue_session("Audit open PRs")
        self.answers("Claude usage limit reached. Your 5-hour usage limit resets at 06:16:41 AEST.")

        self.seat().run_forever(once=True)

        self.assertEqual(self.mock.step_bodies(), [], "no answer step is posted for a provider refusal")
        self.assertEqual(self.mock.session["state"], "failed")
        self.assertTrue(self.mock.ended_bodies, "end() was called with the failure")
        end_body = self.mock.ended_bodies[0]
        self.assertIn("usage limit", end_body.get("error", "").lower())
        self.assertIn("usage limit", end_body.get("model_error", "").lower())

    def test_result_error_with_text_still_fails_the_run(self):
        os.environ["TALVAN_FAKE_NO_LEDGER"] = "1"
        os.environ["TALVAN_FAKE_RESULT_ERROR"] = "HTTP 429: rate limit reached"
        self.mock.queue_session("Fix ENG-109")
        self.answers("Rate limit exceeded, please retry later.")

        self.seat().run_forever(once=True)

        self.assertEqual(self.mock.step_bodies(), [])
        self.assertEqual(self.mock.session["state"], "failed")
        self.assertIn("429", self.mock.ended_bodies[0].get("error", ""))

    def test_lost_second_turn_after_step_one_calls_fails_instead_of_ending_done(self):
        os.environ["TALVAN_FAKE_NO_LEDGER"] = "1"
        brief = self.home / "auto-audit-20261213-0556.md"
        brief.write_text(
            "1. Call tracker_delegate_issue for ENG-93 and ENG-108.\n"
            "2. Call tracker_comment_issue on both issues.\n"
            "3. Call `finish`.\n",
            encoding="utf-8",
        )
        self.mock.queue_session(
            f"Run {brief}",
            transcript=f"Read {brief} and run every step.",
            tools=[
                {"name": "tracker_delegate_issue"},
                {"name": "tracker_comment_issue"},
                {"name": "finish"},
            ],
        )
        self.answers(
            'Delegating both issues.\n```talvan\n'
            '{"calls": [{"name": "tracker_delegate_issue", "input": {"issue": "ENG-93"}, "why": "Review"}]}\n```',
            "You've hit your usage limit for Claude. Your limit will reset at 6:16 AM AEST.",
        )

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1, "only step 1's real work is posted; the refusal is never posted as step 2")
        self.assertEqual(steps[0]["calls"][0]["name"], "tracker_delegate_issue")
        self.assertEqual(self.mock.session["state"], "failed")
        self.assertIn("usage limit", self.mock.ended_bodies[0].get("model_error", "").lower())

    def test_zero_call_turn_while_brief_file_expected_calls_ends_run_failed(self):
        os.environ["TALVAN_FAKE_NO_LEDGER"] = "1"
        brief = self.home / "audit-brief.md"
        brief.write_text(
            "Call tracker_delegate_issue, then tracker_comment_issue, then `finish`.\n",
            encoding="utf-8",
        )
        self.mock.queue_session(
            f"Run {brief}",
            transcript=f"Carry out {brief}.",
            tools=[
                {"name": "tracker_delegate_issue"},
                {"name": "tracker_comment_issue"},
                {"name": "finish"},
            ],
        )
        # Even if the refusal text didn't match known provider patterns, 0 calls while the brief
        # still expected tracker_comment_issue and finish must never end the run done.
        self.answers(
            'Step 1 done.\n```talvan\n'
            '{"calls": [{"name": "tracker_delegate_issue", "input": {"issue": "ENG-93"}, "why": "Delegate"}]}\n```',
            "Temporarily unable to continue right now.",
        )

        self.seat().run_forever(once=True)

        self.assertEqual(len(self.mock.step_bodies()), 1)
        self.assertEqual(self.mock.session["state"], "failed")
        err = self.mock.ended_bodies[0].get("error", "")
        self.assertIn("no Talvan calls", err)
        self.assertNotIn("tracker_", err, "the issue reads plain words, not tool ids")
        self.assertIn("tracker_comment_issue",
                      " ".join(json.dumps(e) for e in read_events()),
                      "the record still names the calls that were missing")

    def test_a_turn_that_used_a_tool_then_hit_the_limit_fails(self):
        # PR 15, send-back 1: the refusal was only caught when the turn made no tool call at all,
        # so a turn that read a file and then hit the limit still ended the run answered.
        os.environ["TALVAN_FAKE_NO_LEDGER"] = "1"
        os.environ["TALVAN_FAKE_TOOLS"] = json.dumps(
            [{"name": "read_file", "input": {"path": "README.md"}}])
        self.mock.queue_session("Audit open PRs")
        self.answers("You've hit your usage limit for Claude. Your limit will reset at 6:16 AM AEST.")

        self.seat().run_forever(once=True)

        self.assertEqual(self.mock.step_bodies(), [],
                         "a refusal after a tool call is never posted as an answer")
        self.assertEqual(self.mock.session["state"], "failed")
        self.assertIn("usage limit",
                      self.mock.ended_bodies[-1].get("model_error", "").lower())

    def test_a_turn_that_used_a_tool_but_posted_no_talvan_call_fails_the_brief(self):
        # The brief check keys on the Talvan block, not on how many shell or file tools the turn
        # used, so a turn that read the brief and then lost the model is still a lost turn.
        os.environ["TALVAN_FAKE_NO_LEDGER"] = "1"
        os.environ["TALVAN_FAKE_TOOLS"] = json.dumps(
            [{"name": "read_file", "input": {"path": "README.md"}}])
        brief = self.home / "audit-brief.md"
        brief.write_text(
            "Call tracker_delegate_issue, then tracker_comment_issue, then `finish`.\n",
            encoding="utf-8",
        )
        self.mock.queue_session(
            f"Run {brief}",
            transcript=f"Carry out {brief}.",
            tools=[
                {"name": "tracker_delegate_issue"},
                {"name": "tracker_comment_issue"},
                {"name": "finish"},
            ],
        )
        self.answers("I read the brief and will pick the rest up next time.")

        self.seat().run_forever(once=True)

        self.assertEqual(self.mock.step_bodies(), [])
        self.assertEqual(self.mock.session["state"], "failed")
        err = self.mock.ended_bodies[-1].get("error", "")
        self.assertIn("no Talvan calls", err)
        self.assertNotIn("tracker_", err)

    def test_a_failed_ending_that_cannot_be_posted_never_closes_as_answered(self):
        # PR 15, send-back 1: when the error end failed, the finally block called a plain end and
        # the lost run closed as answered. It retries with the same reason, then leaves it open.
        os.environ["TALVAN_FAKE_NO_LEDGER"] = "1"
        self.mock.queue_session("Audit open PRs")
        self.answers("Claude usage limit reached. Your 5-hour usage limit resets at 06:16:41 AEST.")
        self.mock.end_failures = 2

        self.seat().run_forever(once=True)

        self.assertTrue(self.mock.ended_bodies, "the seat tried to record the failure")
        for body in self.mock.ended_bodies:
            self.assertTrue(body.get("error"), "every end carries the reason")
            self.assertTrue(body.get("model_error"), "and the model-error marker")
        self.assertNotIn(self.mock.session["state"], ("done", "answered"),
                         "the run is left open, never closed as answered")

    def test_review_round_refusal_ends_failed_not_done(self):
        os.environ["TALVAN_FAKE_NO_LEDGER"] = "1"
        self.mock.queue_session(
            "ENG-93: Review round 2 of 3",
            transcript="Read the work, then call tracker_review_verdict once.",
            tools=[{"name": "tracker_review_verdict"}],
            origin={"kind": "tracker_issue", "issue_id": "iss_93", "hand_on_report": "ags_child", "review_round": "2"},
        )
        self.answers("Claude usage limit reached. Your limit will reset at 6:16 AM AEST.")

        self.seat().run_forever(once=True)

        self.assertEqual(self.mock.step_bodies(), [])
        self.assertEqual(self.mock.session["state"], "failed")
        self.assertIn("usage limit", self.mock.ended_bodies[0].get("error", "").lower())

    def test_provider_refusal_switches_to_next_model_when_order_has_fallback(self):
        self.mock.queue_session(
            "Fix ENG-109",
            models=self.MODELS,
            routes={"plan": "balanced", "job": "routine", "plan_strong": True,
                    "order": ["DeepSeek Flash", "Opus"], "why": None, "limit_reached": False},
        )
        self.answers(
            "Claude usage limit reached. Your 5-hour usage limit resets at 06:16:41 AEST.",
            "Fixed on the fallback model.",
        )

        self.seat().run_forever(once=True)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["text"], "Fixed on the fallback model.")
        self.assertEqual(steps[0]["route"]["from"], "DeepSeek Flash")
        self.assertEqual(steps[0]["route"]["reason"], "out_of_credits")
        self.assertEqual(self.mock.session["state"], "done")

    def test_good_multi_step_brief_completes_as_done(self):
        brief = self.home / "good-brief.md"
        brief.write_text(
            "Call tracker_delegate_issue, then tracker_comment_issue, then `finish`.\n",
            encoding="utf-8",
        )
        self.mock.queue_session(
            f"Run {brief}",
            transcript=f"Carry out {brief}.",
            tools=[
                {"name": "tracker_delegate_issue"},
                {"name": "tracker_comment_issue"},
                {"name": "finish"},
            ],
        )
        self.answers(
            'Delegating.\n```talvan\n'
            '{"calls": [{"name": "tracker_delegate_issue", "input": {"issue": "ENG-93"}, "why": "Delegate"}]}\n```',
            'Commenting and finishing.\n```talvan\n'
            '{"calls": ['
            '{"name": "tracker_comment_issue", "input": {"issue": "ENG-93", "body": "Done"}, "why": "Note"}, '
            '{"name": "finish", "input": {"summary": "All done"}, "why": "Done"}'
            ']}\n```',
        )

        self.seat().run_forever(once=True)

        self.assertEqual(len(self.mock.step_bodies()), 2)
        self.assertEqual(self.mock.session["state"], "done")


if __name__ == "__main__":
    unittest.main()
