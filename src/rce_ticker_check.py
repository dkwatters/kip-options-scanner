"""Ticker check: does each named company exist on a US market, under the name given?

Used as an objective error measure for research answers (how many named companies
are wrong), and later as the council's real fact-check. Read-only Tradier market-data
lookups; no account access, no cost.

Statuses, per candidate:
  ok              - the ticker quotes on Tradier and its description matches the company name
  name_mismatch   - the ticker quotes, but under a different company (likely a wrong ticker)
  not_found       - Tradier does not recognize the ticker
  non_us_format   - a foreign exchange format (e.g. NEX.PA, 2308.TW) that Tradier cannot trade;
                    not counted as an error, reported separately
  missing_ticker  - no ticker given

Errors = name_mismatch + not_found + missing_ticker.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from src.rce_council import company_key

BATCH_SIZE = 50
# Suffixes common on non-US listings, e.g. NEX.PA (Paris), MTRS.ST (Stockholm), 2308.TW (Taiwan).
_FOREIGN_SUFFIX = re.compile(r"\.[A-Z]{1,3}$")
_US_CLASS_SUFFIX = re.compile(r"^[A-Z]{1,5}\.[A-B]$")  # BRK.B, HPS.A-style US share classes


@dataclass
class TickerCheckResult:
    rows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in self.rows:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        return counts

    @property
    def errors(self) -> int:
        counts = self.counts
        return counts.get("not_found", 0) + counts.get("name_mismatch", 0) + counts.get("missing_ticker", 0)

    def as_dict(self) -> dict[str, Any]:
        return {"counts": self.counts, "errors": self.errors, "checked": len(self.rows), "rows": self.rows}


def _is_foreign_format(ticker: str) -> bool:
    if ticker[:1].isdigit():
        return True
    return bool(_FOREIGN_SUFFIX.search(ticker)) and not _US_CLASS_SUFFIX.match(ticker)


def _names_match(expected: str, description: str) -> bool:
    """Loose match: the first significant word of the company name appears in Tradier's description."""
    want = company_key(expected).split()
    got = set(company_key(description).split())
    if not want or not got:
        return True  # nothing to compare; do not call it a mismatch
    return want[0] in got or any(word in got for word in want[:2] if len(word) > 3)


def _quotes(payload: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], set[str]]:
    body = payload.get("quotes") or {}
    raw = body.get("quote") or []
    if isinstance(raw, dict):
        raw = [raw]
    found = {str(q.get("symbol", "")).upper(): q for q in raw if isinstance(q, dict)}
    unmatched_raw = (body.get("unmatched_symbols") or {}).get("symbol") or []
    if isinstance(unmatched_raw, str):
        unmatched_raw = [unmatched_raw]
    return found, {str(s).upper() for s in unmatched_raw}


def check_candidates(
    candidates: Iterable[dict[str, Any]], quote: Callable[[str], dict[str, Any]],
) -> TickerCheckResult:
    """Check candidates against Tradier. ``quote`` takes "AAA,BBB" and returns Tradier's quotes JSON."""
    rows: list[dict[str, Any]] = []
    to_look_up: list[dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        ticker = str(candidate.get("ticker") or "").strip().upper()
        row = {"ticker": ticker or None, "company_name": candidate.get("company_name"), "status": None,
               "tradier_description": None, "exchange": None}
        rows.append(row)
        if not ticker:
            row["status"] = "missing_ticker"
        elif _is_foreign_format(ticker):
            row["status"] = "non_us_format"
        else:
            to_look_up.append(row)
    symbols = sorted({row["ticker"] for row in to_look_up})
    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(symbols), BATCH_SIZE):
        batch_found, _ = _quotes(quote(",".join(symbols[start : start + BATCH_SIZE])))
        found.update(batch_found)
    for row in to_look_up:
        hit = found.get(row["ticker"])
        if hit is None:
            row["status"] = "not_found"
            continue
        row["tradier_description"] = hit.get("description")
        row["exchange"] = hit.get("exch")
        row["status"] = "ok" if _names_match(str(row["company_name"] or ""), str(hit.get("description") or "")) else "name_mismatch"
    return TickerCheckResult(rows)


def tradier_quote_function(client: Any | None = None) -> Callable[[str], dict[str, Any]]:
    """Quote function backed by the repo's read-only Tradier client (TRADIER_API_TOKEN)."""
    if client is None:
        from src.tradier_client import TradierClient

        client = TradierClient()
    return client.get_quote
