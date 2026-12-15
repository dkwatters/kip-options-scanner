"""Blind A/B grading of research lists: make a grading sheet, then reveal and tally.

Step 1, make a sheet. Each --pair is a question label and two saved answers. The script
takes each answer's top 10 ("start here" names first, otherwise the first 10 ranked),
shuffles which one is A and which is B, writes a CSV to fill in, and keeps the answer
key in a separate file. Do not open the key file until grading is done.

    python scripts/blind_grade.py make --out data/research/grading/round1 ^
        --pair "Cybersecurity" path/to/lens/parsed_artifact.json path/to/plain/parsed_artifact.json ^
        --pair "Fintech" ... ...

Step 2, fill in grading.csv (Excel is fine):
    Mark:      Y = belongs, for the right reason; ~ = belongs, but the reason is wrong or shallow; N = does not belong
    Missing:   up to 3 companies you expected but are not on that list, separated by semicolons
    Preferred: A or B, the list you would rather start your research from

Step 3, reveal and tally:
    python scripts/blind_grade.py tally --out data/research/grading/round1
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TOP_N = 10
SHEET = "grading.csv"
KEY = "answer_key_DO_NOT_OPEN.json"
COLUMNS = ["question", "list", "row", "ticker", "company", "why", "mark"]


def load_artifact(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("structured_response"), dict):
        return data["structured_response"]
    return data


def top_list(artifact: dict, limit: int = TOP_N) -> list[dict]:
    candidates = [c for c in artifact.get("candidate_securities") or [] if isinstance(c, dict)]
    starred = [c for c in candidates if c.get("start_here") is True]
    chosen = starred if starred else candidates
    return chosen[:limit]


def make(args: argparse.Namespace) -> int:
    out: Path = args.out
    if (out / SHEET).exists() and not args.force:
        print(f"{out / SHEET} already exists; pass --force to overwrite.", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    rng = random.SystemRandom()
    key: dict[str, dict[str, str]] = {}
    rows: list[list[str]] = [COLUMNS]
    for question, first, second in args.pair:
        sources = [Path(first), Path(second)]
        rng.shuffle(sources)
        key[question] = {"A": str(sources[0]), "B": str(sources[1])}
        for letter, source in zip("AB", sources):
            for index, candidate in enumerate(top_list(load_artifact(source)), start=1):
                why = " ".join(str(candidate.get("inclusion_rationale") or "").split())
                rows.append([question, letter, str(index), str(candidate.get("ticker") or ""),
                             str(candidate.get("company_name") or ""), why, ""])
            rows.append([question, letter, "Missing", "", "", "Up to 3 expected companies not on this list, separated by ;", ""])
        rows.append([question, "", "Preferred", "", "", "A or B: the list you would rather start from", ""])
    with open(out / SHEET, "w", newline="", encoding="utf-8-sig") as handle:
        csv.writer(handle).writerows(rows)
    (out / KEY).write_text(json.dumps(key, indent=2), encoding="utf-8")
    print(f"Grading sheet: {out / SHEET}\nAnswer key (do not open until done): {out / KEY}")
    return 0


def tally(args: argparse.Namespace) -> int:
    out: Path = args.out
    key = json.loads((out / KEY).read_text(encoding="utf-8"))
    with open(out / SHEET, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    results: dict[str, dict] = {}
    for row in rows:
        question, letter, kind, mark = row["question"], row["list"], row["row"], (row["mark"] or "").strip().upper()
        entry = results.setdefault(question, {"A": {"Y": 0, "~": 0, "N": 0, "blank": 0, "missing": 0}, "B": {"Y": 0, "~": 0, "N": 0, "blank": 0, "missing": 0}, "preferred": None})
        if kind == "Preferred":
            entry["preferred"] = mark if mark in {"A", "B"} else None
        elif kind == "Missing":
            entry[letter]["missing"] = len([m for m in mark.split(";") if m.strip()]) if mark else 0
        elif letter in {"A", "B"}:
            entry[letter][mark if mark in {"Y", "~", "N"} else "blank"] += 1
    print(f"{'question':28} {'list':5} {'source':58} {'Y':>3} {'~':>3} {'N':>3} {'miss':>4}  preferred")
    for question, entry in results.items():
        for letter in "AB":
            source = key.get(question, {}).get(letter, "?")
            short = ("..." + source[-55:]) if len(source) > 58 else source
            stats = entry[letter]
            flag = "  <- preferred" if entry["preferred"] == letter else ""
            print(f"{question[:28]:28} {letter:5} {short:58} {stats['Y']:>3} {stats['~']:>3} {stats['N']:>3} {stats['missing']:>4}{flag}")
        if any(entry[letter]["blank"] for letter in "AB") or entry["preferred"] is None:
            print(f"{'':28} note: some marks or the preferred list are blank")
    (out / "results.json").write_text(json.dumps({"key": key, "results": results}, indent=2), encoding="utf-8")
    print(f"\nSaved {out / 'results.json'}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    make_parser = sub.add_parser("make")
    make_parser.add_argument("--out", type=Path, required=True)
    make_parser.add_argument("--pair", nargs=3, action="append", required=True, metavar=("QUESTION", "ANSWER_1", "ANSWER_2"))
    make_parser.add_argument("--force", action="store_true")
    tally_parser = sub.add_parser("tally")
    tally_parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    return make(args) if args.command == "make" else tally(args)


if __name__ == "__main__":
    raise SystemExit(main())
