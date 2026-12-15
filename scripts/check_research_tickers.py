"""Count ticker errors in saved research answers, using Tradier (read-only, free).

Accepts the same inputs as rescore_rce_artifacts.py: persisted parsed_artifact.json files,
council debug records, or folders containing them. Needs TRADIER_API_TOKEN (and
TRADIER_ENVIRONMENT=production for full market data).

    python scripts/check_research_tickers.py data/research/rce_benchmark_runs/lens-test
    python scripts/check_research_tickers.py --details data/research/council_debug/council-20261209T185355Z.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:  # Keys (OPENROUTER_API_KEY, TRADIER_API_TOKEN, ...) from the repo .env; values already set in the shell win.
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:  # pragma: no cover
    pass
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.rce_ticker_check import check_candidates, tradier_quote_function  # noqa: E402


def artifact_files(paths: list[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files += sorted(path.rglob("parsed_artifact.json")) + sorted(path.rglob("council-*.json"))
        elif path.exists():
            files.append(path)
        else:
            print(f"Not found: {path}", file=sys.stderr)
    return files


def load_artifact(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("structured_response"), dict):
        return data["structured_response"]
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--details", action="store_true", help="List every flagged company")
    args = parser.parse_args()

    files = artifact_files(args.paths)
    if not files:
        print("No saved answers found.", file=sys.stderr)
        return 2
    quote = tradier_quote_function()
    print(f"{'file':52} {'n':>3} {'ok':>4} {'errors':>6} {'non-US':>6}")
    for path in files:
        result = check_candidates(load_artifact(path).get("candidate_securities") or [], quote)
        counts = result.counts
        label = str(path)
        label = ("..." + label[-49:]) if len(label) > 52 else label
        print(f"{label:52} {len(result.rows):>3} {counts.get('ok', 0):>4} {result.errors:>6} {counts.get('non_us_format', 0):>6}")
        if args.details:
            for row in result.rows:
                if row["status"] != "ok":
                    seen = f" (Tradier: {row['tradier_description']})" if row["tradier_description"] else ""
                    print(f"      {row['status']:15} {row['ticker'] or '-':10} {row['company_name']}{seen}")
    print("\nerrors = not found on Tradier, or the ticker belongs to a different company. non-US = foreign listing format.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
