"""Offline tests for the OpenRouter adapter and the Research Council (no network, no cost)."""
from __future__ import annotations

import json
import threading
import unittest

from src.rce_benchmark_runner import (
    BenchmarkProviderError, DEFAULT_FIXTURE_DIR, create_provider, load_all_fixtures, run_benchmark,
)
from src.rce_council import (
    CRITIC_SYSTEM_PROMPT, LIVE_COUNCIL_VERIFICATION_MARKER, REFEREE_SYSTEM_PROMPT,
    REVISER_SYSTEM_PROMPT, CouncilConfig, ResearchCouncil, count_agreement, fact_check_candidates,
)
from src.research_conversation import ResearchConversationRequest, create_research_conversation_provider
from src.research_conversation.openai_provider import RCE_SYSTEM_PROMPT
from src.research_conversation.openrouter_provider import (
    LIVE_OPENROUTER_PROVIDER_VERIFICATION_MARKER, OpenRouterCallError,
    OpenRouterResearchConversationProvider, estimate_openrouter_cost, extract_json_object,
)


QUESTION = "Who are the real companies behind the power that runs AI data centers?"
CLAUDE, GPT, DEEPSEEK, REFEREE = (
    "test/claude", "test/gpt", "test/deepseek", "test/referee",
)


def _row(ticker, name, subdomain="power"):
    return {"ticker": ticker, "company_name": name, "subdomain": subdomain,
            "inclusion_rationale": f"{name} supplies {subdomain}.", "confidence": 0.8}


DRAFTS = {
    CLAUDE: [_row("VRT", "Vertiv"), _row("ETN", "Eaton"), _row("CEG", "Constellation Energy")],
    GPT: [_row("VRT", "Vertiv"), _row("ETN", "Eaton"), _row("GEV", "GE Vernova"), _row("bad ticker!", "Nonsense Co")],
    DEEPSEEK: [_row("VRT", "Vertiv"), _row("CEG", "Constellation Energy"), _row("ZZZZ", "Wrong Ticker Inc")],
}
CRITIQUES = {
    CLAUDE: {"reviews": [{"member": "deepseek", "remove": [{"ticker": "ZZZZ", "reason": "not a real listing"}],
                          "add": [{"ticker": "ETN", "company_name": "Eaton", "subdomain": "power", "reason": "core supplier"}]}]},
    GPT: {"reviews": [{"member": "claude", "remove": [], "add": [{"ticker": "GEV", "company_name": "GE Vernova", "reason": "turbines"}]}]},
    DEEPSEEK: {"reviews": []},
}
REVISIONS = {
    CLAUDE: {"candidate_securities": DRAFTS[CLAUDE] + [_row("GEV", "GE Vernova")], "accepted": ["add GEV"], "rejected": []},
    DEEPSEEK: {"candidate_securities": [_row("VRT", "Vertiv"), _row("CEG", "Constellation Energy"), _row("ETN", "Eaton")],
               "accepted": ["remove ZZZZ", "add ETN"], "rejected": []},
}
def _ref(ticker, name, tier, start=False):
    return {**_row(ticker, name), "tier": tier, "start_here": start}


REFEREE_REPLY = {
    # Deliberately out of tier order: code must sort core, adjacent, optional.
    "ranked_candidates": [_ref("CEG", "Constellation Energy", "adjacent"), _ref("VRT", "Vertiv", "core", True),
                          _ref("NVDA", "Nvidia", "core"), _ref("GEV", "GE Vernova", "optional"),
                          _ref("ETN", "Eaton", "core", True)],
    "unresolved_disagreements": [{"ticker": "CEG", "summary": "GPT left it out."}],
    "summary": "Power equipment leads; utilities are adjacent.",
}


def _draft_payload(rows):
    return {"interpretation": {"primary_intent": "theme research", "confidence": 0.8},
            "candidate_securities": rows, "confidence": 0.8}


class FakeOpenRouter:
    """Scripted stand-in for the OpenAI SDK pointed at OpenRouter."""

    def __init__(self, *, failing=(), cost_per_call=0.01, report_cost=True, overrides=None, truncated=()):
        self.truncated = set(truncated)
        self.failing = set(failing)
        self.cost_per_call = cost_per_call
        self.report_cost = report_cost
        self.overrides = overrides or {}
        self.calls = []
        self._lock = threading.Lock()
        self.chat = self
        self.completions = self

    def create(self, **kwargs):
        model = kwargs["model"]
        system = kwargs["messages"][0]["content"]
        role = {RCE_SYSTEM_PROMPT: "draft", CRITIC_SYSTEM_PROMPT: "critique",
                REVISER_SYSTEM_PROMPT: "revise", REFEREE_SYSTEM_PROMPT: "referee"}[system]
        with self._lock:
            self.calls.append((model, role, kwargs))
        if model == "openai/gpt-5.4-mini":
            model = GPT
        if model in self.failing:
            raise RuntimeError(f"upstream error for {model}")
        if (model, role) in self.overrides:
            payload = self.overrides[(model, role)]
        elif role == "draft":
            payload = _draft_payload(DRAFTS[model])
        elif role == "critique":
            payload = CRITIQUES[model]
        elif role == "revise":
            payload = REVISIONS[model]
        else:
            payload = REFEREE_REPLY
        usage = {"prompt_tokens": 1000, "completion_tokens": 500}
        if self.report_cost:
            usage["cost"] = self.cost_per_call
        text = payload if isinstance(payload, str) else json.dumps(payload)
        if (model, role) in self.truncated:
            usage["completion_tokens_details"] = {"reasoning_tokens": 450}
            return {"choices": [{"message": {"content": text[:40]}, "finish_reason": "length"}], "usage": usage}
        return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": usage}


def _council(client, **config):
    members = [
        OpenRouterResearchConversationProvider(CLAUDE, client=client, label="claude"),
        OpenRouterResearchConversationProvider(GPT, client=client, label="gpt"),
        OpenRouterResearchConversationProvider(DEEPSEEK, client=client, label="deepseek"),
    ]
    referee = OpenRouterResearchConversationProvider(REFEREE, client=client, label="referee")
    return ResearchCouncil(members, referee, CouncilConfig(**config))


def _ask(provider):
    return provider.interpret(ResearchConversationRequest(original_question=QUESTION))


class OpenRouterProviderTest(unittest.TestCase):
    def test_interpret_parses_rce_json_and_marks_live_response(self):
        client = FakeOpenRouter()
        response = _ask(OpenRouterResearchConversationProvider(CLAUDE, client=client, label="claude"))
        self.assertFalse(response.errors)
        self.assertEqual(response.metadata.provider_name, "openrouter")
        self.assertEqual(response.structured_response["provider_verification_marker"],
                         LIVE_OPENROUTER_PROVIDER_VERIFICATION_MARKER)
        self.assertEqual([r["ticker"] for r in response.structured_response["candidate_securities"]],
                         ["VRT", "ETN", "CEG"])
        self.assertEqual(response.raw_response["estimated_cost_usd"], 0.01)
        sent = client.calls[0][2]
        self.assertEqual(sent["response_format"], {"type": "json_object"})
        self.assertEqual(sent["extra_body"], {"usage": {"include": True}})

    def test_list_price_estimate_used_when_cost_not_reported(self):
        client = FakeOpenRouter(report_cost=False)
        provider = OpenRouterResearchConversationProvider("openai/gpt-5.4-mini", client=client, label="gpt")
        response = provider.interpret(ResearchConversationRequest(original_question=QUESTION))
        self.assertEqual(response.raw_response["call_records"][0]["cost_source"], "list_price_estimate")
        self.assertAlmostEqual(response.raw_response["estimated_cost_usd"], 0.003)
        self.assertAlmostEqual(estimate_openrouter_cost("openai/gpt-5.4-mini", 1000, 500), 0.003)
        self.assertIsNone(estimate_openrouter_cost("unknown/model", 1000, 500))

    def test_failure_is_reported_not_mocked(self):
        response = _ask(OpenRouterResearchConversationProvider(CLAUDE, client=FakeOpenRouter(failing={CLAUDE})))
        self.assertTrue(response.errors)
        self.assertEqual(response.metadata.provider_name, "openrouter")
        self.assertFalse(response.metadata.fallback_used)
        self.assertEqual(response.structured_response["candidate_securities"], [])

    def test_missing_key_without_client_fails_cleanly(self):
        response = _ask(OpenRouterResearchConversationProvider(CLAUDE, api_key=None))
        self.assertTrue(any("OPENROUTER_API_KEY" in error for error in response.errors))

    def test_retries_once_without_json_mode_when_model_rejects_it(self):
        class Picky(FakeOpenRouter):
            def create(self, **kwargs):
                if "response_format" in kwargs:
                    raise RuntimeError("response_format json_object is not supported")
                return super().create(**kwargs)

        client = Picky()
        response = _ask(OpenRouterResearchConversationProvider(CLAUDE, client=client))
        self.assertFalse(response.errors)
        self.assertNotIn("response_format", client.calls[-1][2])

    def test_extract_json_tolerates_fences_and_preamble(self):
        self.assertEqual(extract_json_object('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(extract_json_object('Here you go: {"a": 2} thanks'), {"a": 2})
        with self.assertRaises(OpenRouterCallError):
            extract_json_object("no json here")


class CouncilRulesTest(unittest.TestCase):
    def test_fact_check_drops_malformed_missing_and_duplicate(self):
        kept, removed = fact_check_candidates([
            _row("vrt", "Vertiv"), _row("VRT", "Vertiv again"), _row("bad ticker!", "X"),
            {"ticker": "ETN", "company_name": ""}, {"ticker": None, "company_name": "No ticker"},
        ])
        self.assertEqual([r["ticker"] for r in kept], ["VRT"])
        self.assertEqual(sorted(r["reason"] for r in removed),
                         ["duplicate_ticker", "invalid_or_missing_ticker", "invalid_or_missing_ticker",
                          "missing_company_name"])

    def test_agreement_is_counted_by_code(self):
        agreement = count_agreement({"a": [_row("VRT", "V")], "b": [_row("vrt", "V"), _row("ETN", "E")]})
        self.assertEqual(agreement, {"VRT": ["a", "b"], "ETN": ["b"]})


class ResearchCouncilTest(unittest.TestCase):
    def test_full_council_runs_every_stage_and_keeps_referee_honest(self):
        client = FakeOpenRouter()
        response = _ask(_council(client))
        self.assertFalse(response.errors, response.errors)
        artifact = response.structured_response
        self.assertEqual(response.metadata.provider_name, "council")
        self.assertEqual(artifact["provider_verification_marker"], LIVE_COUNCIL_VERIFICATION_MARKER)

        final = artifact["candidate_securities"]
        # NVDA invented and removed; tiers sorted core > adjacent > optional, referee order within a tier.
        self.assertEqual([r["ticker"] for r in final], ["VRT", "ETN", "CEG", "GEV"])
        self.assertEqual([r["council_tier"] for r in final], ["core", "core", "adjacent", "optional"])
        labels = {r["ticker"]: r["agreement_label"] for r in final}
        self.assertEqual(labels, {"VRT": "3 of 3", "ETN": "3 of 3", "GEV": "2 of 3", "CEG": "2 of 3"})
        # Independent agreement counts drafts only: ETN and GEV gained support in the critique round.
        independent = {r["ticker"]: r["independent_agreement_label"] for r in final}
        self.assertEqual(independent, {"VRT": "3 of 3", "ETN": "2 of 3", "GEV": "1 of 3", "CEG": "2 of 3"})
        self.assertEqual([r["council_rank"] for r in final], [1, 2, 3, 4])
        self.assertEqual(artifact["council"]["start_here"], ["VRT", "ETN"])
        self.assertEqual(artifact["council"]["tier_counts"], {"core": 2, "adjacent": 1, "optional": 1})

        record = response.raw_response["council_record"]
        self.assertEqual([s["stage"] for s in record["stages"]],
                         ["draft", "critique", "revise", "fact_check", "referee"])
        revise = record["stages"][2]["members"]
        self.assertEqual(revise["gpt"]["status"], "unchanged")
        self.assertEqual(revise["deepseek"]["removed"], ["ZZZZ"])
        self.assertEqual(revise["claude"]["added"], ["GEV"])
        removed = record["stages"][3]["members"]["gpt"]["removed"]
        self.assertEqual(removed[0]["reason"], "invalid_or_missing_ticker")
        self.assertIn("NVDA", " ".join(record["warnings"]))
        self.assertEqual(artifact["council"]["unresolved_disagreements"][0]["ticker"], "CEG")

        roles = sorted(role for _, role, _ in client.calls)
        self.assertEqual(roles, ["critique"] * 3 + ["draft"] * 3 + ["referee"] + ["revise"] * 2)
        self.assertAlmostEqual(response.raw_response["estimated_cost_usd"], 0.09)
        self.assertEqual(response.raw_response["usage"]["input_tokens"], 9000)

    def test_no_critique_mode_skips_the_swap(self):
        client = FakeOpenRouter()
        response = _ask(_council(client, critique_enabled=False))
        self.assertFalse(response.errors)
        roles = sorted(role for _, role, _ in client.calls)
        self.assertEqual(roles, ["draft"] * 3 + ["referee"])
        record = response.raw_response["council_record"]
        self.assertIn("critique_disabled", record["stop_reasons"])
        self.assertTrue(response.metadata.model_name.endswith("|no-critique"))

    def test_critique_with_no_suggestions_skips_revision(self):
        quiet = {(m, "critique"): {"reviews": []} for m in (CLAUDE, GPT, DEEPSEEK)}
        client = FakeOpenRouter(overrides=quiet)
        response = _ask(_council(client))
        self.assertFalse(response.errors)
        self.assertIn("critique_suggested_no_changes", response.raw_response["council_record"]["stop_reasons"])
        self.assertNotIn("revise", [role for _, role, _ in client.calls])

    def test_one_failed_researcher_is_recorded_and_council_continues(self):
        response = _ask(_council(FakeOpenRouter(failing={DEEPSEEK})))
        self.assertFalse(response.errors)
        record = response.raw_response["council_record"]
        self.assertEqual(record["stages"][0]["members"]["deepseek"]["status"], "failed")
        self.assertTrue(all(r["agreement_label"].endswith("of 2") for r in response.structured_response["candidate_securities"]))

    def test_two_failed_researchers_fail_the_run_without_mock(self):
        response = _ask(_council(FakeOpenRouter(failing={DEEPSEEK, GPT})))
        self.assertTrue(response.errors)
        self.assertIn("at least 2", response.errors[0])
        self.assertFalse(response.metadata.fallback_used)
        self.assertNotIn("provider_verification_marker", response.structured_response)

    def test_cost_cap_skips_critique_then_stops_before_referee(self):
        client = FakeOpenRouter(cost_per_call=0.01)
        response = _ask(_council(client, max_cost_usd=0.02))
        self.assertTrue(response.errors)
        self.assertIn("Cost cap", response.errors[0])
        self.assertIn("cost_cap_reached_before_critique", response.raw_response["council_record"]["stop_reasons"])
        self.assertEqual([role for _, role, _ in client.calls].count("referee"), 0)

    def _ledger(self, drafts):
        calls = [{"role": "draft", "member": label, "cost_usd": cost} for label, cost in drafts.items()]
        return {"calls": calls, "total_cost_usd": round(sum(drafts.values()), 6), "cost_complete": True}

    def test_projection_uses_calibrated_stage_shares(self):
        # The Dec 15 live drafts: the old check (largest call x 3) wrongly skipped the critique.
        council = _council(FakeOpenRouter())
        ledger = self._ledger({"claude": 0.249714, "gpt": 0.2014525, "deepseek": 0.0161315})
        self.assertIsNone(council._budget_stop(ledger, "critique", ["claude", "gpt", "deepseek"]))
        self.assertAlmostEqual(ledger["budget_checks"][-1]["projected_stage_usd"], 0.25 * 0.467298, places=5)
        self.assertIsNone(council._budget_stop(ledger, "revision", ["claude", "gpt"]))
        self.assertIsNone(council._budget_stop(ledger, "referee"))
        self.assertAlmostEqual(ledger["budget_checks"][-1]["projected_stage_usd"], 0.6 * 0.249714, places=5)
        tight = _council(FakeOpenRouter(), max_cost_usd=0.55)
        self.assertEqual(tight._budget_stop(self._ledger({"claude": 0.249714, "gpt": 0.2014525, "deepseek": 0.0161315}),
                                            "critique", ["claude", "gpt", "deepseek"]),
                         "cost_cap_projected_before_critique")

    def test_referee_list_is_capped_by_tier_order(self):
        response = _ask(_council(FakeOpenRouter(), max_final=2))
        final = response.structured_response["candidate_securities"]
        self.assertEqual([row["council_tier"] for row in final], ["core", "core"])
        self.assertTrue(any("only the first 2" in w for w in response.raw_response["council_record"]["warnings"]))

    def test_parallel_drafts_can_overshoot_the_soft_limit_then_the_run_stops(self):
        # Documents the soft stop: the three drafts run at once, so spend can pass the limit
        # before the first check. The run then stops; the hard ceiling is the OpenRouter key limit.
        client = FakeOpenRouter(cost_per_call=0.01)
        response = _ask(_council(client, max_cost_usd=0.025))
        record = response.raw_response["council_record"]
        self.assertTrue(response.errors)
        self.assertGreater(record["total_cost_usd"], 0.025)
        self.assertEqual([role for _, role, _ in client.calls].count("referee"), 0)

    def test_unknown_cost_stops_before_spending_more(self):
        client = FakeOpenRouter(report_cost=False)  # test/ models have no list price either
        response = _ask(_council(client))
        record = response.raw_response["council_record"]
        self.assertTrue(response.errors)
        self.assertIn("unknown", response.errors[0])
        self.assertIn("cost_unknown_before_critique", record["stop_reasons"])
        self.assertEqual({role for _, role, _ in client.calls}, {"draft"})

    def test_referee_that_only_invents_companies_fails_the_run(self):
        bad = {(REFEREE, "referee"): {"ranked_candidates": [_row("NVDA", "Nvidia")]}}
        response = _ask(_council(FakeOpenRouter(overrides=bad)))
        self.assertTrue(response.errors)
        self.assertIn("no usable candidates", response.errors[0])

    def test_failed_revision_keeps_the_draft(self):
        broken = {(DEEPSEEK, "revise"): "not json"}
        response = _ask(_council(FakeOpenRouter(overrides=broken)))
        self.assertFalse(response.errors)
        stage = response.raw_response["council_record"]["stages"][2]
        self.assertEqual(stage["members"]["deepseek"]["status"], "failed_kept_draft")
        # The failed call still spent tokens, so it still counts toward cost: 9 calls x $0.01.
        self.assertAlmostEqual(response.raw_response["estimated_cost_usd"], 0.09)


class OutputLimitTest(unittest.TestCase):
    def test_cut_off_draft_is_named_clearly_and_still_costs(self):
        client = FakeOpenRouter(truncated={(GPT, "draft")})
        response = _ask(_council(client))
        self.assertFalse(response.errors)  # two researchers remain
        record = response.raw_response["council_record"]
        self.assertIn("output limit", record["stages"][0]["members"]["gpt"]["error"])
        draft_calls = [c for c in record["calls"] if c.get("role") == "draft"]
        self.assertEqual(len(draft_calls), 3)  # the cut-off call is still counted
        self.assertEqual(sum(1 for c in draft_calls if c.get("finish_reason") == "length"), 1)

    def test_default_output_limit_leaves_room_for_thinking(self):
        provider = OpenRouterResearchConversationProvider(CLAUDE, client=FakeOpenRouter())
        self.assertGreaterEqual(provider.max_output_tokens, 32000)


class JudgingTest(unittest.TestCase):
    def test_critique_is_capped_and_needs_reasons(self):
        many = [{"ticker": f"A{i}", "company_name": f"Co {i}", "reason": "missing"} for i in range(8)]
        unreasoned = [{"ticker": "VRT"}]
        overrides = {(CLAUDE, "critique"): {"reviews": [{"member": "gpt", "add": many, "remove": unreasoned}]}}
        response = _ask(_council(FakeOpenRouter(overrides=overrides)))
        stage = next(s for s in response.raw_response["council_record"]["stages"] if s["stage"] == "critique")
        from_claude = [item for item in stage["feedback"]["gpt"] if item["from"] == "claude"][0]
        self.assertEqual(len(from_claude["add"]), 5)
        self.assertEqual(from_claude["remove"], [])  # no reason given, dropped
        self.assertTrue(any("cap of 5" in w for w in response.warnings))

    def test_referee_may_leave_companies_out_and_bad_tiers_become_optional(self):
        reply = {"ranked_candidates": [_ref("VRT", "Vertiv", "core", True), _ref("ETN", "Eaton", "essential")]}
        response = _ask(_council(FakeOpenRouter(overrides={(REFEREE, "referee"): reply})))
        self.assertFalse(response.errors)
        final = response.structured_response["candidate_securities"]
        self.assertEqual([(r["ticker"], r["council_tier"]) for r in final], [("VRT", "core"), ("ETN", "optional")])
        referee_stage = response.raw_response["council_record"]["stages"][-1]
        self.assertEqual(referee_stage["left_out"], ["CEG", "GEV"])
        self.assertTrue(any("no valid tier" in w for w in response.warnings))

    def test_start_here_is_capped_at_ten(self):
        tickers = [f"T{i}" for i in range(12)]
        drafts = {(m, "draft"): _draft_payload([_row(t, f"Co {t}") for t in tickers]) for m in (CLAUDE, GPT, DEEPSEEK)}
        reply = {"ranked_candidates": [_ref(t, f"Co {t}", "core", True) for t in tickers]}
        overrides = {**drafts, (REFEREE, "referee"): reply}
        response = _ask(_council(FakeOpenRouter(overrides=overrides), critique_enabled=False))
        self.assertEqual(len(response.structured_response["council"]["start_here"]), 10)


class IdentityAndProgressTest(unittest.TestCase):
    def test_same_company_under_two_tickers_counts_once(self):
        agreement = count_agreement({
            "a": [_row("ABBNY", "ABB Ltd (ADR)")],
            "b": [_row("ABB", "ABB")],
            "c": [_row("SIEGY", "Siemens AG"), _row("SMNEY", "Siemens Energy (ADR)")],
        })
        self.assertEqual(agreement["ABB"], ["a", "b"])
        self.assertEqual(agreement["ABBNY"], ["a", "b"])
        self.assertEqual(agreement["SIEGY"], ["c"])  # Siemens and Siemens Energy stay apart
        self.assertEqual(agreement["SMNEY"], ["c"])

    def test_referee_cannot_list_one_company_twice(self):
        drafts = {
            (CLAUDE, "draft"): _draft_payload([_row("ABBNY", "ABB Ltd (ADR)"), _row("VRT", "Vertiv")]),
            (GPT, "draft"): _draft_payload([_row("ABB", "ABB"), _row("VRT", "Vertiv")]),
            (DEEPSEEK, "draft"): _draft_payload([_row("ABB", "ABB Ltd"), _row("VRT", "Vertiv")]),
        }
        reply = {"ranked_candidates": [_ref("ABB", "ABB", "core"), _ref("ABBNY", "ABB", "core"), _ref("VRT", "Vertiv", "core")]}
        response = _ask(_council(FakeOpenRouter(overrides={**drafts, (REFEREE, "referee"): reply}), critique_enabled=False))
        final = response.structured_response["candidate_securities"]
        self.assertEqual([r["ticker"] for r in final], ["ABB", "VRT"])
        self.assertEqual(final[0]["agreement_label"], "3 of 3")
        self.assertEqual(response.raw_response["council_record"]["stages"][-1]["omitted_unanimous"], [])

    def test_progress_lines_report_each_step(self):
        lines = []
        council = _council(FakeOpenRouter())
        council.progress = lines.append
        _ask(council)
        self.assertIn("[draft] started: claude, gpt, deepseek", lines)
        self.assertTrue(any(line.startswith("[draft] claude done") for line in lines))
        self.assertTrue(any(line.startswith("[referee] done") for line in lines))


class TickerFormatTest(unittest.TestCase):
    def test_exchange_names_are_stripped_and_numeric_home_listings_kept(self):
        rows = [_row(t, "Example") for t in ["SU.PA (EURONEXT PARIS)", "6501.T", "2308.TW", "267260.KS",
                                              "POWERINDIA.NS (NSE)", "bad ticker!"]]
        kept, removed = fact_check_candidates(rows)
        self.assertEqual([r["ticker"] for r in kept], ["SU.PA", "6501.T", "2308.TW", "267260.KS", "POWERINDIA.NS"])
        self.assertEqual([r["ticker"] for r in removed], ["BAD TICKER!"])


class WiringTest(unittest.TestCase):
    def test_benchmark_failure_shows_the_real_provider_error(self):
        fixture = load_all_fixtures(DEFAULT_FIXTURE_DIR)[0]
        failing = FakeOpenRouter(failing={CLAUDE, GPT, DEEPSEEK})
        result = run_benchmark(fixture, _council(failing), run_label="council-offline-failure")
        self.assertEqual(result["run_status"], "failed")
        self.assertIn("at least 2", result["error_message"])
        self.assertIn("upstream error", result["error_message"])

    def test_app_factory_builds_council_and_variants(self):
        env = {"RCE_PROVIDER": "council", "OPENROUTER_API_KEY": "test-key"}
        council = create_research_conversation_provider(env).research
        self.assertIsInstance(council, ResearchCouncil)
        self.assertTrue(council.config.critique_enabled)
        self.assertEqual([m.model_name for m in council.members],
                         ["anthropic/claude-sonnet-5.5", "openai/gpt-5.4", "deepseek/deepseek-v4.1-flash"])
        plain = create_research_conversation_provider({**env, "RCE_PROVIDER": "council-no-critique"}).research
        self.assertFalse(plain.config.critique_enabled)
        single = create_research_conversation_provider({**env, "RCE_PROVIDER": "openrouter"})
        self.assertEqual(single.provider_name, "openrouter")

    def test_council_identity_names_every_model_and_variant(self):
        name = _council(FakeOpenRouter()).model_name
        self.assertIn("claude=test/claude", name)
        self.assertIn("gpt=test/gpt", name)
        self.assertIn("referee=test/referee", name)
        self.assertNotEqual(name, _council(FakeOpenRouter(), critique_enabled=False).model_name)

    def test_resume_refuses_a_label_recorded_with_a_different_setup(self):
        import tempfile
        from pathlib import Path

        from src.rce_benchmark_runner import run_benchmarks

        fixture = load_all_fixtures(DEFAULT_FIXTURE_DIR)[:1]
        with tempfile.TemporaryDirectory() as tmp:
            kwargs = dict(run_label="same-label", persist=True, database_path=Path(tmp) / "b.sqlite",
                          artifact_dir=Path(tmp) / "artifacts")
            first = run_benchmarks(fixture, _council(FakeOpenRouter()), **kwargs)
            self.assertEqual(first[0]["run_status"], "success")
            # Same setup: resume skips the finished benchmark.
            self.assertEqual(run_benchmarks(fixture, _council(FakeOpenRouter()), resume=True, **kwargs), [])
            # Different setup under the same label: refused.
            with self.assertRaises(BenchmarkProviderError) as caught:
                run_benchmarks(fixture, _council(FakeOpenRouter(), critique_enabled=False), resume=True, **kwargs)
            self.assertIn("different setup", str(caught.exception))

    def test_benchmark_provider_requires_key_and_never_mocks(self):
        with self.assertRaises(BenchmarkProviderError):
            create_provider("council", env={})
        with self.assertRaises(BenchmarkProviderError):
            create_provider("openrouter", env={"OPENROUTER_API_KEY": "k"})  # no --model
        self.assertIsInstance(create_provider("council", env={"OPENROUTER_API_KEY": "k"}), ResearchCouncil)

    def test_benchmark_run_scores_a_council_response_with_its_own_cost(self):
        fixture = load_all_fixtures(DEFAULT_FIXTURE_DIR)[0]
        result = run_benchmark(fixture, _council(FakeOpenRouter()), run_label="council-offline-test")
        self.assertEqual(result["run_status"], "success", result["error_message"])
        self.assertEqual(result["provider"], "council")
        self.assertTrue(result["provider_verification_valid"])
        self.assertAlmostEqual(result["estimated_cost"], 0.09)
        self.assertIsNotNone(result["overall_score"])


if __name__ == "__main__":
    unittest.main()
