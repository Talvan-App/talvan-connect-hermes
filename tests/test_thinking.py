"""The order Talvan sends, and what the seat says about how it ran.

Pure functions only: no network, no model, no turn. The end-to-end suite proves the
same behaviour through a real wake; this file pins the words and the shapes.
"""

import os
import sys
import types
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

    def test_order_is_capped_at_max_models(self):
        many = [{"label": f"Model {i}", "provider": "p", "model": f"m-{i}", "tier": "low", "cost": 1}
                for i in range(thinking.MAX_MODELS + 10)]
        payload = {"models": many, "routes": {"order": [m["label"] for m in many]}}
        order = thinking.order_of(payload)
        self.assertEqual(len(order), thinking.MAX_MODELS)
        self.assertEqual([m.model for m in order], [f"m-{i}" for i in range(thinking.MAX_MODELS)])

    def test_models_of_drops_empty_model_or_provider(self):
        rows = [
            {"label": "No Model", "provider": "deepseek", "model": "", "tier": "low"},
            {"label": "Missing Model", "provider": "deepseek", "tier": "low"},
            {"label": "No Provider", "provider": "", "model": "deepseek-flash", "tier": "low"},
            {"label": "Missing Provider", "model": "deepseek-flash", "tier": "low"},
            {"label": "Good", "provider": "deepseek", "model": "deepseek-flash", "tier": "low"},
        ]
        self.assertEqual([m.label for m in thinking.models_of({"models": rows})], ["Good"])

    def test_models_of_drops_model_or_provider_over_200_chars(self):
        exact = "a" * thinking.MAX_NAME_LEN
        too_long = "a" * (thinking.MAX_NAME_LEN + 1)
        rows = [
            {"label": "Long Model", "provider": "deepseek", "model": too_long, "tier": "low"},
            {"label": "Long Provider", "provider": too_long, "model": "deepseek-flash", "tier": "low"},
            {"label": "Boundary", "provider": exact, "model": exact, "tier": "low"},
        ]
        self.assertEqual([m.label for m in thinking.models_of({"models": rows})], ["Boundary"])

    def test_models_of_drops_model_or_provider_starting_with_dash(self):
        rows = [
            {"label": "Dash Model", "provider": "deepseek", "model": "-m", "tier": "low"},
            {"label": "Flag Model", "provider": "deepseek", "model": "--eval", "tier": "low"},
            {"label": "Dash Provider", "provider": "--provider", "model": "deepseek-flash", "tier": "low"},
            {"label": "Inner Dash", "provider": "open-router", "model": "deepseek-flash", "tier": "low"},
        ]
        self.assertEqual([m.label for m in thinking.models_of({"models": rows})], ["Inner Dash"])

    def test_models_of_drops_model_or_provider_with_whitespace(self):
        rows = [
            {"label": "Space Model", "provider": "deepseek", "model": "deepseek flash", "tier": "low"},
            {"label": "Tab Model", "provider": "deepseek", "model": "deepseek\tflash", "tier": "low"},
            {"label": "Lead Space Model", "provider": "deepseek", "model": " deepseek-flash", "tier": "low"},
            {"label": "Space Provider", "provider": "deep seek", "model": "deepseek-flash", "tier": "low"},
            {"label": "Newline Provider", "provider": "deepseek\n", "model": "deepseek-flash", "tier": "low"},
            {"label": "DeepSeek Flash", "provider": "deepseek", "model": "deepseek-flash", "tier": "low"},
        ]
        self.assertEqual([m.label for m in thinking.models_of({"models": rows})], ["DeepSeek Flash"])

    def test_models_of_drops_model_or_provider_with_control_chars(self):
        rows = [
            {"label": "Nul Model", "provider": "deepseek", "model": "deepseek\x00flash", "tier": "low"},
            {"label": "Esc Model", "provider": "deepseek", "model": "deepseek\x1b[31m", "tier": "low"},
            {"label": "Del Model", "provider": "deepseek", "model": "deepseek\x7f", "tier": "low"},
            {"label": "Nul Provider", "provider": "deep\x00seek", "model": "deepseek-flash", "tier": "low"},
            {"label": "Esc Provider", "provider": "\x1bdeepseek", "model": "deepseek-flash", "tier": "low"},
            {"label": "Clean", "provider": "deepseek", "model": "deepseek/flash:v1", "tier": "low"},
        ]
        self.assertEqual([m.label for m in thinking.models_of({"models": rows})], ["Clean"])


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

    def test_session_ids_and_byte_counts_are_not_read_as_error_codes(self):
        self.assertEqual(thinking.reason_for("Session id: 20261212_074503_4029\nthe turn failed"),
                         "error")
        self.assertEqual(thinking.reason_for("Session id: 20261212_074503_401\nthe socket closed"),
                         "error")
        self.assertEqual(thinking.reason_for("failed after 4029 bytes"), "error")
        self.assertEqual(thinking.reason_for("connection reset after 4029 bytes"), "unavailable")
        self.assertEqual(
            thinking.reason_for("Session id: 20261212_074402_503\nHTTP 429: rate limit reached"),
            "unavailable",
        )

    def test_auth_outranks_quota_matching_hermes_classifier(self):
        self.assertEqual(
            thinking.reason_for("HTTP 401: key is invalid, blocked or out of funds"),
            "refused",
        )

    def test_ledger_failure_field_takes_precedence_over_stderr(self):
        self.assertEqual(
            thinking.reason_for("Session id: 20261212_074503\nHTTP 429: rate limit",
                                ledger={"failure": "HTTP 402: out of funds"}),
            "out_of_credits",
        )
        self.assertEqual(
            thinking.reason_for("HTTP 429: rate limit",
                                ledger={"failure": "context length exceeded"}),
            "error",
            "a classified ledger failure must not fall through to noisy stderr",
        )

    def test_uses_hermes_failure_reasons_when_available(self):
        seen: list[str] = []
        bots_pkg = types.ModuleType("bots")
        mod = types.ModuleType("bots.failure_reasons")

        def fake_classify(text: str) -> str:
            seen.append(text)
            return {
                "a": "provider_auth_or_access",
                "b": "provider_quota_limit",
                "c": "provider_rate_limit",
                "d": "provider_server_error",
                "e": "model_unavailable",
                "f": "missing_config",
                "g": "context_overflow",
            }.get(text, "unknown")

        mod.classify_agent_error = fake_classify  # type: ignore[attr-defined]
        bots_pkg.failure_reasons = mod  # type: ignore[attr-defined]
        saved = {k: sys.modules.get(k) for k in ("bots", "bots.failure_reasons")}
        sys.modules["bots"] = bots_pkg
        sys.modules["bots.failure_reasons"] = mod
        try:
            self.assertEqual(thinking.reason_for("a"), "refused")
            self.assertEqual(thinking.reason_for("b"), "out_of_credits")
            self.assertEqual(thinking.reason_for("c"), "unavailable")
            self.assertEqual(thinking.reason_for("d"), "unavailable")
            self.assertEqual(thinking.reason_for("e"), "unavailable")
            self.assertEqual(thinking.reason_for("f"), "unavailable")
            self.assertEqual(thinking.reason_for("g"), "error")
            self.assertEqual(seen, ["a", "b", "c", "d", "e", "f", "g"])
        finally:
            for k, old in saved.items():
                if old is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = old

    def test_a_rate_limit_is_never_the_monthly_limit(self):
        # On the job page `limit` reads "the monthly limit for strong models was reached", so a
        # throttled provider must not map to `limit` or show monthly-limit wording.
        model = thinking.models_of(ctx())[0]
        for msg in ("HTTP 429: rate limit reached", "Too Many Requests", "provider rate_limit exceeded"):
            reason = thinking.reason_for(msg)
            self.assertEqual(reason, "unavailable")
            self.assertNotEqual(reason, "limit")
            words = thinking.Switch(left=model, reason=reason).words()
            self.assertEqual(words, "not available")
            self.assertNotIn("limit", words.lower())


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

    def test_sum_usage_adds_tokens_cost_and_latency_across_same_model_retries(self):
        first = thinking.usage_report(ledger(cost=0.01), thinking.models_of(ctx()), None, 400)
        second = thinking.usage_report(ledger(cost=0.02), thinking.models_of(ctx()), None, 600)
        total = thinking.sum_usage([first, second])
        self.assertEqual(total, {
            "model": "deepseek-flash",
            "input_tokens": 2400,
            "output_tokens": 600,
            "cost_usd": 0.03,
            "latency_ms": 1000,
        })

    def test_sum_usage_charges_failed_model_before_switch(self):
        models = thinking.models_of(ctx())
        u_low = thinking.usage_report(ledger(model="deepseek-flash", cost=0.02), models, None, 100)
        u_strong = thinking.usage_report(ledger(model="claude-opus", cost=0.02), models, None, 200)
        total = thinking.sum_usage([u_low, u_strong])
        self.assertEqual(total, {
            "model": "claude-opus",
            "input_tokens": 2400,
            "output_tokens": 600,
            "cost_usd": 0.04,
            "latency_ms": 300,
        })

    def test_sum_usage_drops_cost_when_partly_priced(self):
        models = thinking.models_of(ctx())
        u_priced = thinking.usage_report(ledger(model="deepseek-flash", cost=0.02), models, None, 100)
        u_unknown = thinking.usage_report(
            {**ledger(model="claude-opus", cost=0.0), "cost_status": "unknown"}, models, None, 200)
        self.assertNotIn("cost_usd", thinking.sum_usage([u_unknown, u_unknown]))
        partly_first = thinking.sum_usage([u_priced, u_unknown])
        self.assertNotIn("cost_usd", partly_first, "one unpriced attempt makes step cost unknown")
        self.assertEqual(partly_first["model"], "claude-opus")
        self.assertEqual(partly_first["input_tokens"], 2400)
        self.assertEqual(partly_first["output_tokens"], 600)
        partly_second = thinking.sum_usage([u_unknown, u_priced])
        self.assertNotIn("cost_usd", partly_second)
        self.assertEqual(partly_second["model"], "deepseek-flash")
        # An attempt that recorded zero tokens and no cost does not hide real spend.
        u_zero = {"model": "deepseek-flash", "input_tokens": 0, "output_tokens": 0}
        self.assertEqual(thinking.sum_usage([u_zero, u_priced])["cost_usd"], 0.02)

    def test_report_adds_prior_usage_from_same_model_retries(self):
        c = ctx(["DeepSeek Flash"])
        order = thinking.order_of(c)
        prior = [thinking.usage_report(ledger(cost=0.01), thinking.models_of(c), order[0], 300)]
        report = thinking.report(ctx=c, ledger=ledger(cost=0.02), asked=order[0],
                                 latency_ms=500, prior_usage=prior)
        self.assertEqual(report.usage["cost_usd"], 0.03)
        self.assertEqual(report.usage["input_tokens"], 2400)
        self.assertEqual(report.usage["output_tokens"], 600)
        self.assertEqual(report.usage["latency_ms"], 800)

    def test_report_charges_failed_model_before_switch(self):
        c = ctx(["DeepSeek Flash", "Opus"])
        order = thinking.order_of(c)
        prior = [thinking.usage_report(
            ledger(model="deepseek-flash", cost=0.02, failed=True), thinking.models_of(c), order[0])]
        report = thinking.report(
            ctx=c, ledger=ledger(model="claude-opus", cost=0.02), asked=order[1],
            switches=[thinking.Switch(left=order[0], reason="unavailable")],
            prior_usage=prior)
        self.assertEqual(report.usage["model"], "claude-opus")
        self.assertEqual(report.usage["cost_usd"], 0.04)
        self.assertEqual(report.usage["input_tokens"], 2400)
        self.assertEqual(report.usage["output_tokens"], 600)

    def test_sum_usage_omits_cost_when_an_attempt_left_no_record(self):
        models = thinking.models_of(ctx())
        u_low = thinking.usage_report(ledger(model="deepseek-flash", cost=0.02), models, None, 100)
        u_strong = thinking.usage_report(ledger(model="claude-opus", cost=0.02), models, None, 200)
        unknown = thinking.unknown_usage()

        # Unknown attempt first (e.g. model 1 stalled), priced attempt second.
        after_stall = thinking.sum_usage([unknown, u_strong])
        self.assertNotIn("cost_usd", after_stall)
        self.assertNotIn("cost_unknown", after_stall)
        self.assertEqual(after_stall["model"], "claude-opus")
        self.assertEqual(after_stall["input_tokens"], 1200)
        self.assertEqual(after_stall["output_tokens"], 300)

        # Priced attempt first, unknown attempt second (e.g. model 2 hit ceiling).
        after_ceiling = thinking.sum_usage([u_low, unknown])
        self.assertNotIn("cost_usd", after_ceiling)
        self.assertNotIn("cost_unknown", after_ceiling)
        self.assertEqual(after_ceiling["model"], "deepseek-flash")
        self.assertEqual(after_ceiling["input_tokens"], 1200)

        # An unknown marker alone never produces a phantom usage record or leaks its flag.
        self.assertEqual(thinking.sum_usage([unknown]), {})

        # Latency from an unrecorded retry is still summed while cost stays omitted.
        with_latency = thinking.sum_usage([thinking.unknown_usage(250), u_low])
        self.assertNotIn("cost_usd", with_latency)
        self.assertNotIn("cost_unknown", with_latency)
        self.assertEqual(with_latency["latency_ms"], 350)

        # A bare model record without cost or zero-token confirmation also keeps cost unknown.
        bare_model = thinking.sum_usage([{"model": "claude-opus"}, u_low])
        self.assertNotIn("cost_usd", bare_model)

    def test_report_omits_cost_when_prior_attempt_left_no_record(self):
        c = ctx(["DeepSeek Flash", "Opus"])
        order = thinking.order_of(c)
        report = thinking.report(
            ctx=c, ledger=ledger(model="claude-opus", cost=0.02), asked=order[1],
            switches=[thinking.Switch(left=order[0], reason="stalled", minutes=3)],
            prior_usage=[thinking.unknown_usage()])
        self.assertEqual(report.usage["model"], "claude-opus")
        self.assertEqual(report.usage["input_tokens"], 1200)
        self.assertEqual(report.usage["output_tokens"], 300)
        self.assertNotIn("cost_usd", report.usage)
        self.assertNotIn("cost_unknown", report.usage)
        self.assertEqual(report.route["reason"], "stalled")
        self.assertEqual(report.route["minutes"], 3)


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


class TheUnmatchedOrder(unittest.TestCase):
    """An order a person set and the seat could not run is said on the step, not hidden."""

    def test_an_order_naming_nothing_in_the_list_is_said(self):
        report = thinking.report(ctx=ctx(["Ghost"]), ledger=ledger(), asked=None)
        self.assertEqual(report.note, thinking.NO_ORDER_MATCH)

    def test_an_order_naming_only_rows_the_seat_had_to_drop_is_said(self):
        c = {"models": [{"label": "Blank Provider", "provider": "", "model": "deepseek-flash"}],
             "routes": {"order": ["Blank Provider"]}}
        report = thinking.report(ctx=c, ledger=ledger(), asked=None)
        self.assertEqual(report.note, thinking.NO_ORDER_MATCH)

    def test_an_order_the_seat_ran_says_nothing(self):
        c = ctx(["DeepSeek Flash"])
        report = thinking.report(ctx=c, ledger=ledger(), asked=thinking.order_of(c)[0])
        self.assertEqual(report.note, "")

    def test_a_wake_with_no_models_or_no_order_says_nothing(self):
        for c in ({}, {"models": []}, {"models": MODELS}, {"models": MODELS, "routes": {}},
                  {"models": MODELS, "routes": {"order": []}}):
            self.assertEqual(thinking.report(ctx=c, ledger=ledger(), asked=None).note, "",
                             f"no order to ignore in {c!r}")

    def test_the_line_sits_after_the_models_the_seat_left(self):
        c = ctx(["Ghost"])
        report = thinking.report(
            ctx=c, ledger=ledger(model="gpt-5-mini"), asked=None,
            switches=[thinking.Switch(left=thinking.models_of(c)[0], reason="error"),
                      thinking.Switch(left=thinking.models_of(c)[1], reason="unavailable")])
        self.assertIn("DeepSeek Flash stopped (stopped with an error).", report.note)
        self.assertTrue(report.note.endswith(thinking.NO_ORDER_MATCH))


if __name__ == "__main__":
    unittest.main()
