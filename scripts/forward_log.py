"""Forward-performance log for research lists: record now, check at 1, 3 and 6 months.

Honest only going forward: the models were trained on data that includes past outcomes,
so past periods cannot be backtested. This records each list with today's date and checks
it later against a theme ETF using Tradier closing prices (TRADIER_API_TOKEN).

A research list is not a timing signal; a few months of underperformance does not mean
the list was wrong. Treat this as slow-accumulating evidence, not a verdict.

    python scripts/forward_log.py record --question "Cybersecurity" --etf CIBR --setup council-lenses path/to/parsed_artifact.json
    python scripts/forward_log.py check
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
try:  # Keys (OPENROUTER_API_KEY, TRADIER_API_TOKEN, ...) from the repo .env; values already set in the shell win.
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:  # pragma: no cover
    pass
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LOG_PATH = ROOT / "data" / "research" / "forward_log" / "forward_log.json"
HORIZONS = {"1m": 30, "3m": 91, "6m": 182}
TOP_N = 10


def load_artifact(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("structured_response"), dict):
        return data["structured_response"]
    return data


def groups_from(artifact: dict) -> dict[str, list[str]]:
    """Ticker groups to track: council tiers and start-here when present, else the top 10."""
    candidates = [c for c in artifact.get("candidate_securities") or [] if isinstance(c, dict) and c.get("ticker")]
    groups: dict[str, list[str]] = {}
    if any(c.get("council_tier") for c in candidates):
        for tier in ("core", "adjacent", "optional"):
            groups[tier] = [c["ticker"] for c in candidates if c.get("council_tier") == tier]
        groups["start_here"] = [c["ticker"] for c in candidates if c.get("start_here")]
    else:
        groups["top10"] = [c["ticker"] for c in candidates[:TOP_N]]
    return {name: tickers for name, tickers in groups.items() if tickers}


def read_log(path: Path = LOG_PATH) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def record(question: str, etf: str, setup: str, artifact_path: Path, on: date, path: Path = LOG_PATH) -> dict[str, Any]:
    entry = {
        "id": uuid.uuid4().hex[:12], "recorded_on": on.isoformat(), "question": question,
        "etf": etf.upper(), "setup": setup, "source": str(artifact_path),
        "groups": groups_from(load_artifact(artifact_path)),
    }
    log = read_log(path)
    log.append(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(log, indent=2), encoding="utf-8")
    return entry


def _closes(payload: dict[str, Any]) -> list[tuple[str, float]]:
    days = ((payload.get("history") or {}).get("day")) or []
    if isinstance(days, dict):
        days = [days]
    return [(d["date"], float(d["close"])) for d in days if isinstance(d, dict) and d.get("close") is not None]


def period_return(history: Callable[[str, str, str], dict], ticker: str, start: date, end: date) -> float | None:
    """Close on the first trading day on/after start to the last trading day on/before end."""
    closes = _closes(history(ticker, (start - timedelta(days=1)).isoformat(), (end + timedelta(days=1)).isoformat()))
    first = next((c for d, c in closes if d >= start.isoformat()), None)
    last = next((c for d, c in reversed(closes) if d <= end.isoformat()), None)
    if first is None or last is None or first <= 0:
        return None
    return last / first - 1.0


def check(history: Callable[[str, str, str], dict], today: date, path: Path = LOG_PATH) -> list[dict[str, Any]]:
    report = []
    for entry in read_log(path):
        start = date.fromisoformat(entry["recorded_on"])
        for horizon, days in HORIZONS.items():
            end = start + timedelta(days=days)
            if end > today:
                continue
            etf = period_return(history, entry["etf"], start, end)
            for group, tickers in entry["groups"].items():
                returns = [r for r in (period_return(history, t, start, end) for t in tickers) if r is not None]
                average = sum(returns) / len(returns) if returns else None
                report.append({
                    "question": entry["question"], "setup": entry["setup"], "horizon": horizon, "group": group,
                    "names_priced": f"{len(returns)}/{len(tickers)}", "equal_weight_return": average,
                    "etf": entry["etf"], "etf_return": etf,
                    "vs_etf": (average - etf) if average is not None and etf is not None else None,
                })
    return report


def tradier_history() -> Callable[[str, str, str], dict]:
    from src.tradier_client import TradierAPIError, TradierClient

    client = TradierClient()

    def fetch(ticker: str, start: str, end: str) -> dict:
        try:
            return client.get_price_history(ticker, start=start, end=end)
        except TradierAPIError:
            return {}

    return fetch


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--question", required=True)
    rec.add_argument("--etf", required=True, help="Theme ETF to compare against, e.g. CIBR")
    rec.add_argument("--setup", required=True, help="Which setup produced the list, e.g. council-lenses")
    rec.add_argument("artifact", type=Path)
    sub.add_parser("check")
    args = parser.parse_args()
    if args.command == "record":
        entry = record(args.question, args.etf, args.setup, args.artifact, date.today())
        print(f"Recorded {entry['id']}: {', '.join(f'{k} ({len(v)})' for k, v in entry['groups'].items())}")
        return 0
    rows = check(tradier_history(), date.today())
    if not rows:
        print("Nothing due yet: the first check is 1 month after a list is recorded.")
        return 0
    def pct(value):
        return f"{value:+.1%}" if isinstance(value, (int, float)) else "n/a"

    print(f"{'question':20} {'setup':16} {'when':4} {'group':10} {'priced':>7} {'return':>8} {'ETF':>8} {'vs ETF':>8}")
    for r in rows:
        print(f"{r['question'][:20]:20} {r['setup'][:16]:16} {r['horizon']:4} {r['group']:10} {r['names_priced']:>7} "
              f"{pct(r['equal_weight_return']):>8} {pct(r['etf_return']):>8} {pct(r['vs_etf']):>8}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
