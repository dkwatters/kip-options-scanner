"""Re-score saved RCE answers with scoring v0.1 and v0.2, side by side. No model calls, no cost.

Accepts any mix of:
  - a persisted benchmark run's parsed_artifact.json
    (data/research/rce_benchmark_runs/<label>/<run id>/parsed_artifact.json)
  - a council debug record (data/research/council_debug/council-*.json)
  - a folder; every parsed_artifact.json and council-*.json inside it is scored

Usage:
    python scripts/rescore_rce_artifacts.py --benchmark ai-power-supply-chain data/research/council_debug
    python scripts/rescore_rce_artifacts.py data/research/rce_benchmark_runs/baseline-v0.1-providerfix

When --benchmark is omitted, it is read from each file where possible (a persisted run's
sibling raw_response.json, or a matching research question).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.rce_benchmark_metrics import (  # noqa: E402
    DEFAULT_SCORING_CONFIG_PATH, SCORING_CONFIG_V0_2_PATH, evaluate_benchmark, load_scoring_config,
)
from src.rce_benchmark_runner import DEFAULT_FIXTURE_DIR, load_all_fixtures  # noqa: E402

SHORT = {
    "weighted_candidate_recall": "recall",
    "category_coverage": "categories",
    "ranking_quality": "ranking",
    "candidate_validity": "validity",
    "rationale_completeness": "rationale",
}


def _artifact_files(paths: list[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files += sorted(path.rglob("parsed_artifact.json")) + sorted(path.rglob("council-*.json"))
        elif path.exists():
            files.append(path)
        else:
            print(f"Not found: {path}", file=sys.stderr)
    return files


def _load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("structured_response"), dict):
        return data["structured_response"]
    return data


def _fixture_for(artifact: dict, fixtures: dict[str, dict], requested: str | None) -> dict | None:
    if requested:
        return fixtures.get(requested)
    question = str(artifact.get("original_question") or "").strip().casefold()
    for fixture in fixtures.values():
        if fixture["benchmark"]["research_question"].strip().casefold() == question:
            return fixture
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--benchmark", help="Benchmark id, if the files do not identify it")
    args = parser.parse_args()

    fixtures = {f["benchmark"]["benchmark_id"]: f for f in load_all_fixtures(DEFAULT_FIXTURE_DIR)}
    if args.benchmark and args.benchmark not in fixtures:
        print(f"Unknown benchmark: {args.benchmark}", file=sys.stderr)
        return 2
    v1, v2 = load_scoring_config(DEFAULT_SCORING_CONFIG_PATH), load_scoring_config(SCORING_CONFIG_V0_2_PATH)
    files = _artifact_files(args.paths)
    if not files:
        print("No saved answers found.", file=sys.stderr)
        return 2

    header = f"{'file':44} {'benchmark':28} {'n':>3} {'v0.1':>6} {'v0.2':>6}  " + " ".join(f"{s:>10}" for s in SHORT.values())
    print(header)
    print("-" * len(header))
    for path in files:
        artifact = _load(path)
        fixture = _fixture_for(artifact, fixtures, args.benchmark)
        label = str(path.relative_to(Path.cwd())) if path.is_absolute() and Path.cwd() in path.parents else str(path)
        label = ("..." + label[-41:]) if len(label) > 44 else label
        if fixture is None:
            print(f"{label:44} (benchmark unknown; pass --benchmark)")
            continue
        old = evaluate_benchmark(fixture, artifact, config=v1)
        new = evaluate_benchmark(fixture, artifact, config=v2)
        count = len(artifact.get("candidate_securities") or [])
        parts = " ".join(f"{new.metrics[key]:>10.2f}" for key in SHORT)
        print(f"{label:44} {fixture['benchmark']['benchmark_id'][:28]:28} {count:>3} "
              f"{old.overall_score:>6.3f} {new.overall_score:>6.3f}  {parts}")
    print("\nMetric columns are v0.2. n = companies returned.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
