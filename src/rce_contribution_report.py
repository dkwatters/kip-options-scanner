"""Who contributed what in a council run (reads a saved run; no model calls, no cost).

For each researcher (and its perspective, if the run used them) the report answers:
- What did it find that no other researcher found in its first draft?
- What happened to those finds: kept by the referee (tier, start-here) or left out?
- What changes did it suggest to the others in the critique, and which were accepted?
- Which of its accepted suggestions reached the final list?

It also breaks the final list down by where each company came from: named by every
researcher, by some, by one (which one), or only added during the critique.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.rce_council import _ticker, fact_check_candidates, ticker_identities

REPORT_VERSION = "council-contribution-report-v0.1"


def load_saved_run(path: str | Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return (council_record, final_candidates) from a saved run.

    Accepts a council_debug_run.py JSON file, a benchmark run folder holding
    raw_response.json and parsed_artifact.json, or either of those two files.
    """
    path = Path(path)
    if path.is_dir():
        raw_file, parsed_file = path / "raw_response.json", path / "parsed_artifact.json"
    elif path.name in ("raw_response.json", "parsed_artifact.json"):
        raw_file, parsed_file = path.parent / "raw_response.json", path.parent / "parsed_artifact.json"
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = data.get("raw_response") or {}
        structured = data.get("structured_response") or {}
        return _record(raw, path), list(structured.get("candidate_securities") or [])
    raw = json.loads(raw_file.read_text(encoding="utf-8"))
    parsed = json.loads(parsed_file.read_text(encoding="utf-8")) if parsed_file.exists() else {}
    return _record(raw, path), list((parsed or {}).get("candidate_securities") or [])


def _record(raw: dict[str, Any], path: Path) -> dict[str, Any]:
    record = (raw or {}).get("council_record")
    if not isinstance(record, dict):
        raise ValueError(f"{path} is not a council run (no council_record). Single-model runs have no contributions to split.")
    return record


def _stage(record: dict[str, Any], name: str) -> dict[str, Any]:
    for stage in record.get("stages") or []:
        if stage.get("stage") == name:
            return stage
    return {}


def build_contribution_report(record: dict[str, Any], final: list[dict[str, Any]]) -> dict[str, Any]:
    draft_stage = _stage(record, "draft")
    drafts: dict[str, list[dict[str, Any]]] = {}
    for label, info in (draft_stage.get("members") or {}).items():
        if info.get("status") == "ok":
            drafts[label] = fact_check_candidates(info.get("candidates") or [])[0]
    critique_stage = _stage(record, "critique")
    feedback: dict[str, list[dict[str, Any]]] = critique_stage.get("feedback") or {}
    revise_members = _stage(record, "revise").get("members") or {}

    # One identity per company, so ABB and ABBNY count as one find.
    named_rows: dict[str, list[dict[str, Any]]] = {f"draft:{label}": rows for label, rows in drafts.items()}
    named_rows["final"] = [row for row in final if isinstance(row, dict)]
    named_rows["suggested"] = [
        add for items in feedback.values() for item in items for add in item.get("add") or [] if isinstance(add, dict)
    ]
    identity = ticker_identities(named_rows)

    def ident(ticker: Any) -> str:
        t = _ticker(ticker)
        return identity.get(t, t)

    final_by_identity: dict[str, dict[str, Any]] = {}
    for row in named_rows["final"]:
        final_by_identity.setdefault(ident(row.get("ticker")), row)

    def fate(ticker: Any) -> dict[str, Any]:
        row = final_by_identity.get(ident(ticker))
        if row is None:
            return {"in_final": False}
        return {"in_final": True, "final_ticker": row.get("ticker"), "tier": row.get("council_tier"),
                "start_here": bool(row.get("start_here"))}

    drafted_by: dict[str, set[str]] = {}
    names: dict[str, str] = {}
    for label, rows in drafts.items():
        for row in rows:
            key = ident(row.get("ticker"))
            drafted_by.setdefault(key, set()).add(label)
            names.setdefault(key, str(row.get("company_name") or ""))

    def changed(label: str, kind: str) -> set[str]:
        info = revise_members.get(label) or {}
        return {ident(t) for t in info.get(kind) or []}

    lenses = record.get("lenses") or {}
    members: dict[str, Any] = {}
    for label, rows in drafts.items():
        unique = []
        for row in rows:
            key = ident(row.get("ticker"))
            if drafted_by.get(key) == {label} and key not in {ident(u["ticker"]) for u in unique}:
                outcome = fate(row.get("ticker"))
                if not outcome["in_final"] and key in changed(label, "removed"):
                    outcome["dropped_by_own_revision"] = True
                unique.append({"ticker": _ticker(row.get("ticker")), "company_name": row.get("company_name"), **outcome})

        given = []
        for target, items in feedback.items():
            for item in items:
                if item.get("from") != label:
                    continue
                target_info = revise_members.get(target) or {}
                revised = target_info.get("status") == "revised"
                for kind, change_kind in (("remove", "removed"), ("add", "added")):
                    for suggestion in item.get(kind) or []:
                        ticker = _ticker(suggestion.get("ticker"))
                        accepted = revised and ident(ticker) in changed(target, change_kind)
                        entry = {"to": target, "action": kind, "ticker": ticker,
                                 "reason": suggestion.get("reason"), "accepted": accepted}
                        entry.update({"final": fate(ticker)} if kind == "add" else {"still_in_final": fate(ticker)["in_final"]})
                        given.append(entry)

        own = revise_members.get(label) or {}
        members[label] = {
            "perspective": lenses.get(label),
            "perspective_name": str(lenses.get(label) or "").split(".")[0] or None,
            "draft_count": len(rows),
            "unique_finds": unique,
            "unique_kept": sum(1 for u in unique if u["in_final"]),
            "unique_starred": sum(1 for u in unique if u.get("start_here")),
            "suggestions_given": given,
            "suggestions_accepted": sum(1 for g in given if g["accepted"]),
            "accepted_adds_in_final": sum(1 for g in given if g["action"] == "add" and g["accepted"] and g["final"]["in_final"]),
            "accepted_removes_kept_out": sum(
                1 for g in given if g["action"] == "remove" and g["accepted"] and not g["still_in_final"]
            ),
            "own_revision": {"status": own.get("status"), "added": own.get("added") or [], "removed": own.get("removed") or []},
        }

    member_count = len(drafts)
    sources = {"all": 0, "some": 0, "one": {label: 0 for label in drafts}, "critique_only": 0}
    final_rows = []
    for row in named_rows["final"]:
        by = sorted(drafted_by.get(ident(row.get("ticker")), set()))
        if not by:
            sources["critique_only"] += 1
            source = "critique_only"
        elif len(by) == member_count:
            sources["all"] += 1
            source = "all"
        elif len(by) == 1:
            sources["one"][by[0]] += 1
            source = f"only {by[0]}"
        else:
            sources["some"] += 1
            source = "some"
        final_rows.append({"ticker": row.get("ticker"), "company_name": row.get("company_name"),
                           "tier": row.get("council_tier"), "start_here": bool(row.get("start_here")),
                           "drafted_by": by, "source": source})

    return {
        "report_version": REPORT_VERSION,
        "council_version": record.get("version"),
        "question": record.get("question"),
        "used_perspectives": bool(lenses),
        "critique_enabled": record.get("critique_enabled"),
        "draft_overlap": (record.get("draft_overlap") or {}).get("average"),
        "critique_ran": bool(critique_stage),
        "stop_reasons": list(record.get("stop_reasons") or []),
        "final_count": len(final_rows),
        "final_sources": sources,
        "final": final_rows,
        "members": members,
    }


def format_contribution_report(report: dict[str, Any]) -> str:
    lines = ["WHO CONTRIBUTED WHAT", f"Question: {report.get('question')}"]
    overlap = report.get("draft_overlap")
    lines.append(
        f"Perspectives: {'on' if report['used_perspectives'] else 'off'}   "
        f"Critique: {'on' if report.get('critique_enabled') else 'off'}   "
        + (f"First-draft overlap: {overlap:.0%}" if isinstance(overlap, (int, float)) else "")
    )
    if report.get("critique_enabled") and not report.get("critique_ran"):
        lines.append("NOTE: the critique round did not run (" + ", ".join(report.get("stop_reasons") or ["unknown"])
                     + "), so the critique lines below are empty.")
    s = report["final_sources"]
    lines.append(
        f"Final list ({report['final_count']}): named by all {s['all']}, by some {s['some']}, "
        + ", ".join(f"only {label} {n}" for label, n in s["one"].items())
        + f", added in critique {s['critique_only']}"
    )
    for label, m in report["members"].items():
        lines.append("")
        title = f"{label.upper()}" + (f" - {m['perspective_name']}" if m.get("perspective_name") else "")
        lines.append(title)
        lines.append(f"  First draft: {m['draft_count']} companies, {len(m['unique_finds'])} that no one else named; "
                     f"{m['unique_kept']} kept in final ({m['unique_starred']} start-here)")
        for u in m["unique_finds"]:
            if u["in_final"]:
                status = f"kept, {u.get('tier')}" + (", start here" if u.get("start_here") else "")
            elif u.get("dropped_by_own_revision"):
                status = "dropped after critique"
            else:
                status = "left out by referee"
            lines.append(f"    {u['ticker']:8} {str(u.get('company_name') or '')[:34]:34} {status}")
        if not report.get("critique_ran"):
            continue
        given = m["suggestions_given"]
        removes = [g for g in given if g["action"] == "remove"]
        adds = [g for g in given if g["action"] == "add"]
        lines.append(
            f"  Critique: suggested {len(removes)} cut(s), {len(adds)} add(s); "
            f"{m['suggestions_accepted']} accepted; {m['accepted_adds_in_final']} accepted add(s) reached the final list; "
            f"{m['accepted_removes_kept_out']} accepted cut(s) stayed out"
        )
        for g in given:
            mark = "accepted" if g["accepted"] else "rejected"
            tail = ""
            if g["action"] == "add" and g["accepted"]:
                tail = " -> in final" if g["final"]["in_final"] else " -> not in final"
            elif g["action"] == "remove" and g["accepted"]:
                tail = " -> stayed out" if not g["still_in_final"] else " -> still in final (another researcher kept it)"
            lines.append(f"    {g['action']:6} {g['ticker']:8} for {g['to']:9} {mark}{tail}")
    return "\n".join(lines)
