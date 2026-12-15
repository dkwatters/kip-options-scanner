"""Show who contributed what in a saved council run. Free: reads files only, calls no model.

Usage:
  python scripts/council_contribution_report.py data/research/council_debug/council-council-lenses-<ts>.json
  python scripts/council_contribution_report.py <benchmark run folder with raw_response.json>
  python scripts/council_contribution_report.py <file> --json      # machine-readable
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.rce_contribution_report import build_contribution_report, format_contribution_report, load_saved_run  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+", type=Path, help="Saved council run file(s) or benchmark run folder(s)")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of text")
    args = parser.parse_args(argv)
    status = 0
    for path in args.paths:
        try:
            record, final = load_saved_run(path)
        except (OSError, ValueError) as error:
            print(f"{path}: {error}", file=sys.stderr)
            status = 1
            continue
        report = build_contribution_report(record, final)
        print(json.dumps(report, indent=2) if args.json else format_contribution_report(report))
        print()
    return status


if __name__ == "__main__":
    raise SystemExit(main())
