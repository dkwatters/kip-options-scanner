"""Offline tests for the council contribution report (no network, no cost)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.rce_council import COUNCIL_LENSES
from src.rce_contribution_report import build_contribution_report, format_contribution_report, load_saved_run
from tests.test_rce_council import FakeOpenRouter, _ask, _council


def _run(lenses=True):
    council = _council(FakeOpenRouter())
    if lenses:
        for member in council.members:
            member.lens = COUNCIL_LENSES[member.label]
    response = _ask(council)
    return response.raw_response["council_record"], response.structured_response["candidate_securities"]


class ContributionReportTest(unittest.TestCase):
    def setUp(self):
        record, final = _run()
        self.report = build_contribution_report(record, final)
        self.members = self.report["members"]

    def test_unique_finds_and_their_fate(self):
        # GPT alone drafted GE Vernova; the referee kept it as optional.
        gpt = self.members["gpt"]["unique_finds"]
        self.assertEqual([u["ticker"] for u in gpt], ["GEV"])
        self.assertTrue(gpt[0]["in_final"])
        self.assertEqual(gpt[0]["tier"], "optional")
        # DeepSeek alone drafted ZZZZ; it dropped it after Claude's critique.
        deepseek = self.members["deepseek"]["unique_finds"]
        self.assertEqual([u["ticker"] for u in deepseek], ["ZZZZ"])
        self.assertFalse(deepseek[0]["in_final"])
        self.assertTrue(deepseek[0]["dropped_by_own_revision"])
        # Claude named nothing the others missed; invalid tickers never count as finds.
        self.assertEqual(self.members["claude"]["unique_finds"], [])
        self.assertNotIn("BAD TICKER!", [u["ticker"] for u in gpt])

    def test_critique_suggestions_and_acceptance(self):
        claude = self.members["claude"]
        actions = {(g["action"], g["ticker"], g["to"]): g for g in claude["suggestions_given"]}
        self.assertTrue(actions[("remove", "ZZZZ", "deepseek")]["accepted"])
        self.assertTrue(actions[("add", "ETN", "deepseek")]["accepted"])
        self.assertEqual(claude["suggestions_accepted"], 2)
        self.assertEqual(claude["accepted_adds_in_final"], 1)
        self.assertEqual(claude["accepted_removes_kept_out"], 1)
        self.assertEqual(self.members["gpt"]["accepted_adds_in_final"], 1)
        self.assertEqual(self.members["deepseek"]["suggestions_given"], [])

    def test_final_sources_and_perspectives(self):
        sources = self.report["final_sources"]
        self.assertEqual(sources["all"], 1)          # VRT
        self.assertEqual(sources["some"], 2)         # ETN, CEG
        self.assertEqual(sources["one"]["gpt"], 1)   # GEV
        self.assertEqual(sources["critique_only"], 0)
        self.assertEqual(self.report["final_count"], 4)
        self.assertTrue(self.report["used_perspectives"])
        self.assertEqual(self.members["deepseek"]["perspective_name"], "International and mid-cap scout")
        text = format_contribution_report(self.report)
        self.assertIn("DEEPSEEK - International and mid-cap scout", text)
        self.assertIn("dropped after critique", text)

    def test_skipped_critique_is_stated_not_shown_as_zeros(self):
        from tests.test_rce_council import FakeOpenRouter, _ask, _council as council

        response = _ask(council(FakeOpenRouter(cost_per_call=0.01), max_cost_usd=0.025))
        report = build_contribution_report(response.raw_response["council_record"],
                                           response.structured_response["candidate_securities"])
        self.assertFalse(report["critique_ran"])
        text = format_contribution_report(report)
        self.assertIn("critique round did not run", text)
        self.assertNotIn("Critique: suggested", text)

    def test_reads_debug_file_and_benchmark_folder(self):
        record, final = _run(lenses=False)
        with tempfile.TemporaryDirectory() as tmp:
            debug = Path(tmp) / "council-council-x.json"
            debug.write_text(json.dumps({"raw_response": {"council_record": record},
                                         "structured_response": {"candidate_securities": final}}))
            folder = Path(tmp) / "run"
            folder.mkdir()
            (folder / "raw_response.json").write_text(json.dumps({"council_record": record}))
            (folder / "parsed_artifact.json").write_text(json.dumps({"candidate_securities": final}))
            for path in (debug, folder, folder / "raw_response.json"):
                loaded_record, loaded_final = load_saved_run(path)
                report = build_contribution_report(loaded_record, loaded_final)
                self.assertFalse(report["used_perspectives"])
                self.assertEqual(report["final_count"], 4)
            single = Path(tmp) / "single.json"
            single.write_text(json.dumps({"raw_response": {}, "structured_response": {}}))
            with self.assertRaises(ValueError):
                load_saved_run(single)


if __name__ == "__main__":
    unittest.main()
