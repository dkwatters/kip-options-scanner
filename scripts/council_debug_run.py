"""Run the Research Council once on one benchmark question and save its full record.

For diagnosing a council run: prints each stage (which researchers succeeded, what
the critique changed, what the fact-check removed, what the referee kept), every
error and warning, and the cost, then saves the whole record as JSON.

Usage (needs OPENROUTER_API_KEY; costs about the same as one council question):
    python scripts/council_debug_run.py --benchmark ai-power-supply-chain
    python scripts/council_debug_run.py --question "Who makes the power gear for AI data centers?"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:  # Keys (OPENROUTER_API_KEY, TRADIER_API_TOKEN, ...) from the repo .env; values already set in the shell win.
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:  # pragma: no cover
    pass
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.rce_benchmark_runner import DEFAULT_FIXTURE_DIR, load_all_fixtures  # noqa: E402
from src.rce_council import build_default_council  # noqa: E402
from src.research_conversation import (  # noqa: E402
    ResearchConversationRequest, apply_research_launch_policy, with_rce_diagnostics,
)
from src.research_conversation.openrouter_provider import OPENROUTER_API_KEY_ENV  # noqa: E402

DEFAULT_OUTPUT_DIR = ROOT / "data" / "research" / "council_debug"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--benchmark", help="Benchmark id whose question to ask")
    group.add_argument("--question", help="Your own research question")
    parser.add_argument("--no-critique", action="store_true")
    parser.add_argument("--lenses", action="store_true", help="Give each researcher its own lens (council v0.3)")
    parser.add_argument(
        "--single", metavar="MODEL",
        help="Run one OpenRouter model alone instead of the council, e.g. openai/gpt-5.4 (for comparisons)",
    )
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()

    key = os.environ.get(OPENROUTER_API_KEY_ENV)
    if not key:
        print(f"{OPENROUTER_API_KEY_ENV} is not set.", file=sys.stderr)
        return 2
    question, context = args.question, {}
    if args.benchmark:
        matches = [f for f in load_all_fixtures(DEFAULT_FIXTURE_DIR) if f["benchmark"]["benchmark_id"] == args.benchmark]
        if not matches:
            print(f"Unknown benchmark: {args.benchmark}", file=sys.stderr)
            return 2
        question = matches[0]["benchmark"]["research_question"]
        context = {"benchmark_id": args.benchmark}

    if args.single:
        from src.research_conversation.openrouter_provider import OpenRouterResearchConversationProvider

        provider = OpenRouterResearchConversationProvider(args.single, api_key=key, label=args.single.split("/")[-1])
        setup = "single-" + args.single.split("/")[-1]
        print(f"Running {args.single} alone; this usually takes 1-2 minutes.", file=sys.stderr, flush=True)
    else:
        provider = build_default_council(
            key, critique_enabled=not args.no_critique, lenses=args.lenses,
            progress=lambda message: print("  ..." + message, file=sys.stderr, flush=True),
        )
        setup = "council-lenses" if args.lenses else ("council-no-critique" if args.no_critique else "council")
        print("Running the council; this usually takes 3-5 minutes.", file=sys.stderr, flush=True)
    response = provider.interpret(ResearchConversationRequest(original_question=question, context=context))
    response = with_rce_diagnostics(apply_research_launch_policy(response), selected_provider_name="council")
    raw = response.raw_response or {}
    record = raw.get("council_record", {})

    print(f"Question: {question}\n")
    for stage in record.get("stages", []):
        name = stage.get("stage")
        if name == "draft":
            for label, info in stage["members"].items():
                detail = f"{info.get('candidate_count')} companies" if info["status"] == "ok" else info.get("error")
                print(f"[draft]      {label:9} {info['status']:7} {detail}")
        elif name == "critique":
            for label, info in stage["members"].items():
                print(f"[critique]   {label:9} {info['status']:7} {info.get('reviews') or info.get('error')}")
        elif name == "revise":
            for label, info in stage["members"].items():
                extra = {k: info[k] for k in ("added", "removed", "error", "reason") if info.get(k)}
                print(f"[revise]     {label:9} {info['status']:17} {extra}")
        elif name == "fact_check":
            for label, info in stage["members"].items():
                removed = [f"{r.get('ticker')} ({r.get('reason')})" for r in info["removed"]]
                print(f"[fact-check] {label:9} kept {info['kept']:3}  removed {removed}")
        elif name == "referee":
            print(f"[referee]    kept {stage['kept']}  tiers {stage.get('tier_counts')}  left out {len(stage.get('left_out', []))}  "
                  f"invented-removed {stage['removed_invented']}  left-out-unanimous {stage['omitted_unanimous']}")
    final = (response.structured_response or {}).get("candidate_securities") or []
    if final:
        print("\nFinal ranking (agreement: independent / after critique; * = start here):" if record
              else "\nAnswer, in the model's order:")
        tier = None
        for row in final:
            if row.get("council_tier") and row.get("council_tier") != tier:
                tier = row.get("council_tier")
                print(f"  -- {str(tier).upper()} --")
            if not record:  # a single model: no tiers, agreement or council rank
                print(f"  {final.index(row) + 1:>2}.  {row.get('ticker'):10} {row.get('company_name')}")
                continue
            star = "*" if row.get("start_here") else " "
            agree = f"{row.get('independent_agreement_label', '?')} / {row.get('agreement_label', '?')}"
            print(f"  {row.get('council_rank', '?'):>2}.{star} {row.get('ticker'):8} {agree:14} {row.get('company_name')}")
    overlap = record.get("draft_overlap") or {}
    if overlap:
        print(f"\nDraft overlap: average {overlap.get('average', 0):.0%}  " +
              "  ".join(f"{pair} {value:.0%}" for pair, value in overlap.get("pairs", {}).items()))
    print(f"Stop reasons: {record.get('stop_reasons')}")
    print(f"Errors:   {response.errors or 'none'}")
    print(f"Warnings: {response.warnings or 'none'}")
    usage = raw.get("usage", {})
    cost = raw.get("estimated_cost_usd_partial", raw.get("estimated_cost_usd")) or 0
    print(f"Cost: ${cost:.4f}  tokens in/out: "
          f"{usage.get('input_tokens')}/{usage.get('output_tokens')}  calls: {len(record.get('calls', []))}")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    path = args.output_dir / f"council-{setup}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps({
        "setup": setup,
        "model": provider.model_name,
        "question": question,
        "errors": response.errors,
        "warnings": response.warnings,
        "raw_response": raw,
        "structured_response": response.structured_response,
    }, indent=2, default=str), encoding="utf-8")
    print(f"\nFull record saved to {path}")
    if record:
        from src.rce_contribution_report import build_contribution_report, format_contribution_report

        print("\n" + format_contribution_report(build_contribution_report(record, final)))
    return 1 if response.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
