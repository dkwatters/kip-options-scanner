"""Offline tests for the lens milestone tools: lenses, overlap, ticker check, blind grading, forward log."""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from datetime import date
from pathlib import Path

from src.rce_council import COUNCIL_LENSES, ResearchCouncil, draft_overlap
from src.rce_ticker_check import check_candidates
from src.research_conversation import create_research_conversation_provider
from tests.test_rce_council import CLAUDE, FakeOpenRouter, _ask, _council, _row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import blind_grade  # noqa: E402
import forward_log  # noqa: E402


class LensTest(unittest.TestCase):
    def test_lenses_reach_draft_critique_and_referee(self):
        client = FakeOpenRouter()
        council = _council(client)
        for member in council.members:
            member.lens = COUNCIL_LENSES[member.label]
        response = _ask(council)
        self.assertFalse(response.errors)
        draft = next(kw for model, role, kw in client.calls if model == CLAUDE and role == "draft")
        self.assertIn("Supply-chain mapper", draft["messages"][1]["content"])
        critique = next(kw for model, role, kw in client.calls if model == CLAUDE and role == "critique")
        critique_payload = json.loads(critique["messages"][1]["content"])
        self.assertIn("your_lens", critique_payload)
        self.assertIn("skeptic", critique_payload["review_as_skeptic"])
        referee = next(kw for _, role, kw in client.calls if role == "referee")
        self.assertIn("member_lenses", json.loads(referee["messages"][1]["content"]))
        self.assertTrue(response.metadata.model_name.endswith("|lenses"))
        self.assertEqual(set(response.raw_response["council_record"]["lenses"]), {"claude", "gpt", "deepseek"})

    def test_no_lens_council_sends_no_lens(self):
        client = FakeOpenRouter()
        _ask(_council(client))
        draft = next(kw for model, role, kw in client.calls if model == CLAUDE and role == "draft")
        self.assertNotIn("RESEARCH LENS", draft["messages"][1]["content"])

    def test_factory_builds_lens_council(self):
        council = create_research_conversation_provider({"RCE_PROVIDER": "council-lenses", "OPENROUTER_API_KEY": "k"}).research
        self.assertIsInstance(council, ResearchCouncil)
        self.assertTrue(council.config.critique_enabled)
        self.assertTrue(all(member.lens for member in council.members))


class OverlapTest(unittest.TestCase):
    def test_overlap_per_pair_and_average(self):
        overlap = draft_overlap({
            "a": [_row("ETN", "Eaton"), _row("VRT", "Vertiv"), _row("TT", "Trane")],
            "b": [_row("ETN", "Eaton"), _row("VRT", "Vertiv"), _row("DUK", "Duke Energy")],
            "c": [_row("ABBNY", "ABB Ltd (ADR)")],
        })
        self.assertEqual(overlap["pairs"]["a|b"], 0.5)  # 2 shared of 4
        self.assertEqual(overlap["pairs"]["a|c"], 0.0)
        self.assertAlmostEqual(overlap["average"], round(0.5 / 3, 4))

    def test_council_records_overlap(self):
        response = _ask(_council(FakeOpenRouter()))
        self.assertIn("average", response.raw_response["council_record"]["draft_overlap"])


class TickerCheckTest(unittest.TestCase):
    def quote(self, symbols):
        known = {"ETN": "Eaton Corp PLC", "VRT": "Vertiv Holdings Co", "ZZZZ": "Zebra Zoo Inc"}
        asked = symbols.split(",")
        quotes = [{"symbol": s, "description": known[s], "exch": "N"} for s in asked if s in known]
        return {"quotes": {"quote": quotes, "unmatched_symbols": {"symbol": [s for s in asked if s not in known]}}}

    def test_statuses_and_error_count(self):
        result = check_candidates([
            {"ticker": "ETN", "company_name": "Eaton Corporation"},
            {"ticker": "vrt", "company_name": "Vertiv"},
            {"ticker": "ZZZZ", "company_name": "Wrong Ticker Industries"},
            {"ticker": "NOPE", "company_name": "Made Up Co"},
            {"ticker": "NEX.PA", "company_name": "Nexans"},
            {"ticker": "2308.TW", "company_name": "Delta Electronics"},
            {"ticker": "", "company_name": "No Ticker"},
        ], self.quote)
        statuses = [row["status"] for row in result.rows]
        self.assertEqual(statuses, ["ok", "ok", "name_mismatch", "not_found", "non_us_format", "non_us_format", "missing_ticker"])
        self.assertEqual(result.errors, 3)

    def test_single_quote_payload_shape(self):
        result = check_candidates([{"ticker": "ETN", "company_name": "Eaton"}],
                                  lambda s: {"quotes": {"quote": {"symbol": "ETN", "description": "Eaton Corp PLC"}}})
        self.assertEqual(result.rows[0]["status"], "ok")


class BlindGradeTest(unittest.TestCase):
    def test_make_hides_sources_and_tally_reveals_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            lens = {"candidate_securities": [{"ticker": f"L{i}", "company_name": f"Lens {i}", "start_here": i < 3} for i in range(12)]}
            plain = {"candidate_securities": [{"ticker": f"P{i}", "company_name": f"Plain {i}"} for i in range(12)]}
            (tmp / "lens.json").write_text(json.dumps(lens))
            (tmp / "plain.json").write_text(json.dumps(plain))
            out = tmp / "round"
            blind_grade.make(Namespace(out=out, pair=[["Cyber", str(tmp / "lens.json"), str(tmp / "plain.json")]], force=False))
            with open(out / blind_grade.SHEET, newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.DictReader(handle))
            sheet_text = (out / blind_grade.SHEET).read_text(encoding="utf-8-sig")
            self.assertNotIn("lens.json", sheet_text)
            self.assertNotIn("plain.json", sheet_text)
            key = json.loads((out / blind_grade.KEY).read_text())
            lens_letter = "A" if key["Cyber"]["A"].endswith("lens.json") else "B"
            listed = [r for r in rows if r["list"] == lens_letter and r["row"].isdigit()]
            self.assertEqual([r["ticker"] for r in listed], ["L0", "L1", "L2"])  # start-here names only
            self.assertEqual(len([r for r in rows if r["list"] != lens_letter and r["row"].isdigit()]), 10)
            for r in rows:
                if r["row"].isdigit():
                    r["mark"] = "Y" if r["list"] == lens_letter else "N"
                elif r["row"] == "Preferred":
                    r["mark"] = lens_letter
                elif r["row"] == "Missing":
                    r["mark"] = "CRWD; PANW" if r["list"] == lens_letter else ""
            with open(out / blind_grade.SHEET, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=blind_grade.COLUMNS)
                writer.writeheader()
                writer.writerows(rows)
            blind_grade.tally(Namespace(out=out))
            results = json.loads((out / "results.json").read_text())["results"]["Cyber"]
            self.assertEqual(results["preferred"], lens_letter)
            self.assertEqual(results[lens_letter]["Y"], 3)
            self.assertEqual(results[lens_letter]["missing"], 2)


class ForwardLogTest(unittest.TestCase):
    def test_record_and_check_against_etf(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            artifact = {"candidate_securities": [
                {"ticker": "AAA", "council_tier": "core", "start_here": True},
                {"ticker": "BBB", "council_tier": "adjacent"},
            ]}
            (tmp / "a.json").write_text(json.dumps(artifact))
            log = tmp / "log.json"
            forward_log.record("Cyber", "ETFX", "council-lenses", tmp / "a.json", date(2026, 1, 2), path=log)
            prices = {"AAA": (100, 120), "BBB": (50, 45), "ETFX": (10, 11)}

            def history(ticker, start, end):
                first, last = prices[ticker]
                return {"history": {"day": [{"date": "2026-01-02", "close": first}, {"date": "2026-01-30", "close": last}]}}

            rows = forward_log.check(history, date(2026, 2, 15), path=log)
            by_group = {r["group"]: r for r in rows}
            self.assertEqual({r["horizon"] for r in rows}, {"1m"})
            self.assertAlmostEqual(by_group["core"]["equal_weight_return"], 0.2)
            self.assertAlmostEqual(by_group["adjacent"]["equal_weight_return"], -0.1)
            self.assertAlmostEqual(by_group["core"]["vs_etf"], 0.1)


if __name__ == "__main__":
    unittest.main()
