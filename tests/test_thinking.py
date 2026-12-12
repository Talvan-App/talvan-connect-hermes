"""The order Talvan sends, and what the seat says about how it ran.

Pure functions only: no network, no model, no turn. The end-to-end suite proves the
same behaviour through a real wake; this file pins the words and the shapes.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked import thinking  # noqa: E402

MODELS = [
    {"label": "DeepSeek Flash", "provider": "deepseek", "model": "deepseek-flash",
     "tier": "low", "cost": 1},
    {"label": "Opus", "provider": "anthropic", "model": "claude-opus",
     "tier": "strong", "cost": 3},
]


def ctx(order=None, why=None, job="routine"):
    routes = {"plan": "balanced", "job": job, "plan_strong": True, "order": order or [],
              "why": why, "limit_reached": False}
    return {"models": MODELS, "routes": routes}


def ledger(model="deepseek-flash", cost=0.04, failed=False):
    return {"model": model, "provider": "deepseek", "estimated_cost_usd": cost,
            "input_tokens": 1200, "output_tokens": 300, "total_tokens": 1500,
            "api_calls": 2, "session_id": "s1", "completed": not failed, "failed": failed}


class TheOrder(unittest.TestCase):
    def test_the_order_is_the_labels_the_wake_names_first_to_last(self):
        order = thinking.order_of(ctx(["Opus", "DeepSeek Flash"]))
        self.assertEqual([m.label for m in order], ["Opus", "DeepSeek Flash"])

    def test_a_label_may_be_spelled_as_the_model_id_in_any_case(self):
        order = thinking.order_of(ctx(["CLAUDE-OPUS", "deepseek flash"]))
        self.assertEqual([m.model for m in order], ["claude-opus", "deepseek-flash"])

    def test_no_models_means_the_seat_uses_its_own(self):
        self.assertEqual(thinking.order_of({}), [])
        self.assertEqual(thinking.order_of({"models": [], "routes": {"order": ["Opus"]}}), [])
        self.assertEqual(thinking.order_of({"models": MODELS, "routes": {}}), [])
        self.assertEqual(thinking.order_of({"models": MODELS}), [])

    def test_a_label_the_list_does_not_have_is_skipped_not_fatal(self):
        order = thinking.order_of(ctx(["Ghost", "Opus"]))
        self.assertEqual([m.label for m in order], ["Opus"])

    def test_a_model_named_twice_is_tried_once(self):
        order = thinking.order_of(ctx(["Opus", "claude-opus"]))
        self.assertEqual([m.label for m in order], ["Opus"])


class TheReason(unittest.TestCase):
    def test_the_codes_talvan_reads(self):
        self.assertEqual(thinking.reason_for("HTTP 402: insufficient credits"), "out_of_credits")
        self.assertEqual(thinking.reason_for("Your credit balance is too low"), "out_of_credits")
        self.assertEqual(thinking.reason_for("HTTP 401: invalid api key"), "refused")
        self.assertEqual(thinking.reason_for("Refusing this startup model override in non-interactive mode."),
                         "refused")
        self.assertEqual(thinking.reason_for("HTTP 429: rate limit reached"), "unavailable")
        self.assertEqual(thinking.reason_for("model not found"), "unavailable")
        self.assertEqual(thinking.reason_for("connection refused"), "unavailable")
        self.assertEqual(thinking.reason_for("the socket closed"), "error")
        self.assertEqual(thinking.reason_for(""), "error")

    def test_a_rate_limit_is_never_the_monthly_limit(self):
        # On the job page `limit` reads "the monthly limit for strong models was reached", so a
        # throttled provider must not borrow that word.
        self.assertNotIn("limit", thinking.REASONS)


class TheUsageReport(unittest.TestCase):
    def test_the_step_carries_the_model_that_answered_its_tokens_and_its_cost(self):
        out = thinking.usage_report(ledger(), thinking.models_of(ctx()), None, 18400)
        self.assertEqual(out, {"model": "deepseek-flash", "input_tokens": 1200,
                               "output_tokens": 300, "cost_usd": 0.04, "latency_ms": 18400})

    def test_a_model_the_ledger_spells_as_a_label_lands_on_talvans_row(self):
        out = thinking.usage_report(ledger(model="DeepSeek Flash"), thinking.models_of(ctx()))
        self.assertEqual(out["model"], "deepseek-flash")

    def test_a_model_the_list_does_not_have_is_reported_as_it_stands(self):
        out = thinking.usage_report(ledger(model="some-other-model"), thinking.models_of(ctx()))
        self.assertEqual(out["model"], "some-other-model")

    def test_no_ledger_is_no_report(self):
        self.assertEqual(thinking.usage_report({}, thinking.models_of(ctx())), {})
        self.assertEqual(thinking.usage_report(None, [], None), {})

    def test_a_cost_that_is_not_an_amount_is_left_out(self):
        out = thinking.usage_report(ledger(cost="a lot"), thinking.models_of(ctx()))
        self.assertNotIn("cost_usd", out)
        self.assertEqual(out["model"], "deepseek-flash")

    def test_an_unknown_zero_cost_is_left_out_not_reported_as_free(self):
        raw = {**ledger(cost=0.0), "cost_status": "unknown"}
        out = thinking.usage_report(raw, thinking.models_of(ctx()))
        self.assertNotIn("cost_usd", out)
        self.assertEqual(out["model"], "deepseek-flash")

    def test_a_provider_prefixed_model_id_matches_its_row(self):
        c = ctx(["DeepSeek Flash"])
        order = thinking.order_of(c)
        report = thinking.report(ctx=c, ledger=ledger(model="deepseek/deepseek-flash"),
                                 asked=order[0])
        self.assertEqual(report.usage["model"], "deepseek-flash")
        self.assertEqual(report.route, {}, "provider/model spelling is the same model, not a switch")


class TheRouteReport(unittest.TestCase):
    def test_a_step_that_never_moved_says_nothing(self):
        report = thinking.report(ctx=ctx(["DeepSeek Flash"]), ledger=ledger(),
                                 asked=thinking.order_of(ctx(["DeepSeek Flash"]))[0])
        self.assertEqual(report.route, {})

    def test_a_strong_model_on_a_planning_job_says_why_it_ran(self):
        c = ctx(["Opus", "DeepSeek Flash"], why="planning", job="planning")
        report = thinking.report(ctx=c, ledger=ledger(model="claude-opus", cost=1.2),
                                 asked=thinking.order_of(c)[0])
        self.assertEqual(report.route, {"to": "Opus", "why": "planning"})
        self.assertEqual(report.usage["model"], "claude-opus")

    def test_a_low_cost_model_on_a_planning_job_says_nothing_about_being_strong(self):
        c = ctx(["DeepSeek Flash"], why="planning", job="planning")
        report = thinking.report(ctx=c, ledger=ledger(), asked=thinking.order_of(c)[0])
        self.assertEqual(report.route, {})

    def test_a_model_that_failed_is_named_with_the_one_that_ran_and_why(self):
        c = ctx(["DeepSeek Flash", "Opus"])
        order = thinking.order_of(c)
        report = thinking.report(
            ctx=c, ledger=ledger(model="claude-opus", cost=1.2), asked=order[1],
            switches=[thinking.Switch(left=order[0], reason="unavailable")])
        self.assertEqual(report.route, {"from": "DeepSeek Flash", "to": "Opus",
                                        "reason": "unavailable", "why": "failures", "failed": 1})
        self.assertEqual(report.note, "", "one move needs no note: the route line says it")

    def test_a_stalled_model_carries_its_minutes(self):
        c = ctx(["DeepSeek Flash", "Opus"])
        order = thinking.order_of(c)
        report = thinking.report(
            ctx=c, ledger=ledger(model="claude-opus"), asked=order[1],
            switches=[thinking.Switch(left=order[0], reason="stalled", minutes=3)])
        self.assertEqual(report.route["reason"], "stalled")
        self.assertEqual(report.route["minutes"], 3)

    def test_two_models_left_keep_both_on_the_trace(self):
        c = ctx(["DeepSeek Flash", "Opus"])
        order = thinking.order_of(c)
        report = thinking.report(
            ctx=c, ledger=ledger(model="claude-opus"), asked=order[1],
            switches=[thinking.Switch(left=order[0], reason="out_of_credits"),
                      thinking.Switch(left=order[1], reason="error")])
        self.assertEqual(report.route["from"], "Opus")
        self.assertEqual(report.route["to"], "Opus", "the ledger still names what served")
        self.assertIn("DeepSeek Flash stopped (out of credits).", report.note)
        self.assertIn("Opus stopped (stopped with an error).", report.note)

    def test_hermes_moving_on_its_own_chain_is_said_not_hidden(self):
        c = ctx(["DeepSeek Flash"])
        order = thinking.order_of(c)
        report = thinking.report(ctx=c, ledger=ledger(model="claude-opus"), asked=order[0])
        self.assertEqual(report.route["from"], "DeepSeek Flash")
        self.assertEqual(report.route["to"], "Opus")
        self.assertEqual(report.route["reason"], thinking.OWN_CHAIN)
        self.assertEqual(report.usage["model"], "claude-opus")

    def test_hermes_moving_to_an_unlisted_model_is_still_said_and_reported(self):
        c = ctx(["DeepSeek Flash"])
        order = thinking.order_of(c)
        report = thinking.report(ctx=c, ledger=ledger(model="gpt-5-mini"), asked=order[0])
        self.assertEqual(report.usage["model"], "gpt-5-mini")
        self.assertEqual(report.route, {"from": "DeepSeek Flash", "to": "gpt-5-mini",
                                        "reason": thinking.OWN_CHAIN})

    def test_a_run_that_ended_because_every_model_failed_moved_nowhere(self):
        c = ctx(["DeepSeek Flash", "Opus"])
        order = thinking.order_of(c)
        report = thinking.report(
            ctx=c, ledger=ledger(model="claude-opus", failed=True), asked=order[1],
            switches=[thinking.Switch(left=order[0], reason="unavailable"),
                      thinking.Switch(left=order[1], reason="refused")],
            to_name="")
        self.assertNotIn("to", report.route)
        self.assertEqual(report.route["from"], "Opus")


if __name__ == "__main__":
    unittest.main()
