"""Scoring v0.2 removes three v0.1 penalties unrelated to research quality."""
from __future__ import annotations

import unittest

from src.rce_benchmark_metrics import (
    DEFAULT_SCORING_CONFIG_PATH, SCORING_CONFIG_V0_2_PATH, _category_name_matches, evaluate_benchmark,
    load_scoring_config,
)
from src.rce_benchmark_runner import DEFAULT_FIXTURE_DIR, load_all_fixtures
from src.research_conversation import validate_rce_candidate_entities


def _fixture():
    return next(f for f in load_all_fixtures(DEFAULT_FIXTURE_DIR) if f["benchmark"]["benchmark_id"] == "ai-power-supply-chain")


def _artifact(extra: int):
    rows = [
        {"ticker": "ETN", "company_name": "Eaton", "category": "Electrical equipment and power distribution",
         "inclusion_rationale": "Switchgear and UPS.", "confidence": 0.9},
        {"ticker": "VRT", "company_name": "Vertiv", "category": "Data center power and cooling",
         "inclusion_rationale": "Power and thermal systems.", "confidence": 0.9},
    ] + [
        {"ticker": f"X{i}", "company_name": f"Extra {i}", "category": "Cooling",
         "inclusion_rationale": "Relevant supplier.", "confidence": 0.6}
        for i in range(extra)
    ]
    return validate_rce_candidate_entities({"original_question": "q", "candidate_securities": rows})


class ScoringV02Test(unittest.TestCase):
    def setUp(self):
        self.v1 = load_scoring_config(DEFAULT_SCORING_CONFIG_PATH)
        self.v2 = load_scoring_config(SCORING_CONFIG_V0_2_PATH)

    def test_weights_unchanged(self):
        self.assertEqual(self.v1["overall_weights"], self.v2["overall_weights"])
        self.assertEqual(self.v1["penalties"], self.v2["penalties"])

    def test_longer_lists_are_no_longer_penalized_for_validity(self):
        short = evaluate_benchmark(_fixture(), _artifact(0), config=self.v2).metrics["candidate_validity"]
        long = evaluate_benchmark(_fixture(), _artifact(40), config=self.v2).metrics["candidate_validity"]
        self.assertEqual((short, long), (1.0, 1.0))
        old_long = evaluate_benchmark(_fixture(), _artifact(40), config=self.v1).metrics["candidate_validity"]
        self.assertLess(old_long, 0.1)  # the v0.1 behaviour this fixes

    def test_rationale_no_longer_requires_role_summary(self):
        self.assertEqual(evaluate_benchmark(_fixture(), _artifact(5), config=self.v1).metrics["rationale_completeness"], 0.0)
        self.assertEqual(evaluate_benchmark(_fixture(), _artifact(5), config=self.v2).metrics["rationale_completeness"], 1.0)

    def test_categories_covered_by_meaning_or_by_their_companies(self):
        result = evaluate_benchmark(_fixture(), _artifact(0), config=self.v2)
        covered = {row["category_name"]: row["returned"] for row in result.category_results}
        self.assertTrue(covered["Electrical and power management"])  # ETN/VRT belong to it
        self.assertFalse(covered["Generic software"])
        self.assertTrue(_category_name_matches("Grid construction", {"grid construction and contracting"}))
        self.assertFalse(_category_name_matches("Grid construction", {"cooling and thermal management"}))


if __name__ == "__main__":
    unittest.main()
