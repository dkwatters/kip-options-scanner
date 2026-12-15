"""Research Council v0.1: several researcher agents, one critique round, one referee.

Flow for one research question (see docs/research/POE-B007_RCE_Council_v0.1.md):

1. Draft      - each researcher agent answers independently with the standard RCE
                prompt (parallel).
2. Critique   - each researcher reviews the OTHER researchers' lists (optional), at
                most 5 adds and 5 removes per list, each with a reason.
3. Revise     - each researcher fixes its own list once, given the critiques aimed
                at it. Skipped when the critiques suggest no changes.
4. Fact-check - deterministic rules, not AI: drop malformed or missing tickers and
                duplicates; annotate the rest with the existing entity validation.
5. Agreement  - deterministic counts of how many researchers named each ticker, both
                independently (drafts, before the critique) and after the critique.
6. Referee    - a separate agent judges the combined candidates: it sorts them into
                core / adjacent / optional tiers, may leave weak fits out, and marks
                at most 10 "start here" names. It may only use companies that some
                researcher named; agreement counts are computed by code and cannot be
                altered by the referee.

The council implements the same ``interpret`` protocol as every RCE provider, so the
app and the benchmark runner can use it without special handling. There is no mock
fallback anywhere in this module: failures are recorded and surfaced.
"""
from __future__ import annotations

import copy
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from src.research_conversation import (
    ProviderMetadata,
    RCE_PARSER_MODE,
    RCE_SCHEMA_VERSION,
    TICKER_PATTERN,
    ResearchConversationRequest,
    ResearchConversationResponse,
    empty_research_conversation_structure,
    rce_candidate_count,
    utc_now,
    validate_rce_candidate_entities,
    with_rce_diagnostics,
)


COUNCIL_PROVIDER_NAME = "council"
COUNCIL_VERSION = "rce-council-v0.4"  # v0.3 adds optional lenses; with lenses off it behaves as v0.2
MAX_CRITIQUE_ITEMS = 5          # per reviewed list, for each of "add" and "remove"
MAX_START_HERE = 10             # referee's "start here" shortlist
COUNCIL_TIERS = ("core", "adjacent", "optional")

# Research lenses (v0.3): each researcher looks at the theme from a different angle,
# so the council's members make different mistakes instead of the same ones.
COUNCIL_LENSES: dict[str, str] = {
    "claude": (
        "Supply-chain mapper. Map the theme as a value chain, layer by layer: inputs and materials, "
        "components, equipment, integration, operators and services. Make sure every layer that matters "
        "is represented, including less obvious mid-cap and upstream suppliers, and say which layer each "
        "company sits in."
    ),
    "gpt": (
        "Customer-side follower. Identify who buys what this theme sells, then list the publicly traded "
        "companies that SELL to those buyers. Do not list the buyers themselves unless they also sell into the "
        "theme. Include a company only if you can name concrete evidence that buyers are paying it for this: "
        "a disclosed order, contract, backlog, or named customer. Put that evidence in the rationale. "
        "If you cannot name evidence, leave the company out."
    ),
    "deepseek": (
        "International and mid-cap scout. The large US leaders will be covered by other researchers. "
        "Concentrate on companies listed outside the US and on mid and small caps, wherever in the theme they "
        "sit. Include at most 10 US large caps. For non-US companies put only the home-market ticker in the "
        "ticker field (for example SU.PA or 6501.T) and name the exchange in the rationale, never in the ticker."
    ),
}
LIVE_COUNCIL_VERIFICATION_MARKER = "LIVE_RCE_COUNCIL_RESPONSE"
DEFAULT_COUNCIL_MAX_COST_USD = 1.00
MIN_SUCCESSFUL_MEMBERS = 2
MAX_FINAL_CANDIDATES = 40
SKEPTIC_REVIEW = (
    "Review as a skeptic. Suggest removing names that are only loosely connected to the question, popular with "
    "the theme but without concrete involvement, speculative pre-revenue stories, or included only because of "
    "their size. Each removal must say what evidence is missing."
)
RATIONALE_PREVIEW_CHARS = 200

CRITIC_SYSTEM_PROMPT = """You are a researcher agent on a research council. You already produced your own candidate list for this research question. Now review the OTHER members' candidate lists for the same question.

For each list, flag only what you are confident about, and give a one-line reason for every item:
- remove: at most 5 candidates that are off-topic for the question, not publicly traded, defunct, acquired, or listed under a wrong ticker.
- add: at most 5 important companies clearly missing from that list. Prefer the most important omissions; do not pad.

Be specific and brief. Do not give buy, sell or hold advice.
Respond with one JSON object only, in this shape:
{"reviews": [{"member": "<member label>", "remove": [{"ticker": "...", "reason": "..."}], "add": [{"ticker": "...", "company_name": "...", "subdomain": "...", "reason": "..."}]}]}"""

REVISER_SYSTEM_PROMPT = """You are a researcher agent on a research council. Other members reviewed your candidate list for this research question. Decide which of their suggestions to accept. Accept a suggestion only if you agree it improves the list for the question; reject the others with a short reason. Then return your full revised list.

Do not give buy, sell or hold advice.
Respond with one JSON object only, in this shape:
{"candidate_securities": [{"ticker": "...", "company_name": "...", "subdomain": "...", "inclusion_rationale": "...", "confidence": 0.0}], "accepted": ["short description"], "rejected": [{"suggestion": "...", "reason": "..."}]}"""

REFEREE_SYSTEM_PROMPT = """You are the referee agent for a research council. You did not write any of the candidate lists. Combine the members' final lists into one ranked research universe for the research question.

Your job is to judge, not to merge. Rules:
- Only use companies that appear in at least one member list. Never add a new company.
- Put every company you keep in one tier:
  - core: the question is mainly about this company's business.
  - adjacent: clearly involved, but the theme is a smaller part of its business.
  - optional: a loose or speculative fit.
- Keep at most {max_final} companies. The list is for a person to research, so a shorter, well-judged list is better than a complete one. Leave out companies that do not belong; you do not have to keep every company.
- Every optional company needs a rationale that says why it is still worth a look.
- Rank companies within each tier by how central they are to the question.
- Mark at most 10 companies as start_here: the best first places to research.
- Two agreement counts are given. "independent" counts members that named a company before seeing each other's lists; "after_critique" counts them after the critique round. Independent agreement is stronger evidence, because agreement after the critique can come from persuasion.
- Write one short inclusion_rationale for each company you keep.
- List unresolved disagreements: companies the members clearly disagreed about.
- If member_lenses are given, each member answered from a different angle on purpose. A company named by only one member may reflect that member's lens rather than a weak fit; judge it on its merits.
- Do not give buy, sell or hold advice.

Respond with one JSON object only, in this shape:
{{"ranked_candidates": [{{"ticker": "...", "company_name": "...", "subdomain": "...", "tier": "core", "start_here": true, "inclusion_rationale": "...", "confidence": 0.0}}], "unresolved_disagreements": [{{"ticker": "...", "summary": "..."}}], "summary": "..."}}""".format(max_final=MAX_FINAL_CANDIDATES)


class CouncilAgent(Protocol):
    """What a council seat needs: the RCE call plus a JSON call for council roles."""

    model_name: str
    label: str

    def interpret(self, request: ResearchConversationRequest) -> ResearchConversationResponse: ...

    def complete_json(self, system: str, user: str, *, role: str) -> tuple[dict[str, Any], Any]: ...


@dataclass(frozen=True)
class CouncilConfig:
    critique_enabled: bool = True
    max_cost_usd: float = DEFAULT_COUNCIL_MAX_COST_USD
    max_final: int = MAX_FINAL_CANDIDATES
    parallel: bool = True


class CouncilError(RuntimeError):
    pass


def _record_dict(record: Any) -> dict[str, Any]:
    if record is None:
        return {}
    if hasattr(record, "as_dict"):
        return record.as_dict()
    return dict(record) if isinstance(record, dict) else {"record": str(record)}


# The council's own format check. It accepts everything the shared TICKER_PATTERN accepts,
# plus numeric home-market listings with an exchange suffix (6501.T, 2308.TW, 267260.KS,
# 600406.SS). The shared pattern, which the app also uses, is unchanged.
COUNCIL_TICKER_PATTERN = re.compile(r"^(?:[A-Z][A-Z0-9.-]{0,15}|[0-9]{3,6}\.[A-Z]{1,2})$")


def _ticker(value: Any) -> str:
    # Models sometimes append the exchange: "SU.PA (EURONEXT PARIS)" -> "SU.PA".
    text = re.sub(r"\s*\([^)]*\)\s*$", "", str(value or "").strip())
    return text.strip().upper()


def _compact(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "ticker": _ticker(row.get("ticker")),
            "company_name": str(row.get("company_name") or ""),
            "subdomain": str(row.get("subdomain") or row.get("category") or ""),
            "inclusion_rationale": str(row.get("inclusion_rationale") or "")[:RATIONALE_PREVIEW_CHARS],
        }
        for row in candidates
        if isinstance(row, dict)
    ]


def _confidence(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, number))


def _normalize_candidate(row: dict[str, Any]) -> dict[str, Any]:
    subdomain = str(row.get("subdomain") or row.get("category") or "")
    return {
        "ticker": _ticker(row.get("ticker")) or None,
        "company_name": str(row.get("company_name") or "").strip(),
        "inclusion_rationale": str(row.get("inclusion_rationale") or "").strip(),
        "subdomain": subdomain,
        "category": str(row.get("category") or subdomain),
        "confidence": _confidence(row.get("confidence")),
    }


def fact_check_candidates(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministic rules: keep well-formed, unique tickers with a company name.

    This checks format and duplicates only. It does not confirm that a ticker is
    currently listed; that needs a live security-master lookup (not wired in v0.1).
    """
    kept: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in candidates:
        if not isinstance(raw, dict):
            continue
        row = _normalize_candidate(raw)
        ticker = row["ticker"] or ""
        if not ticker or not COUNCIL_TICKER_PATTERN.match(ticker):
            removed.append({"ticker": ticker or None, "company_name": row["company_name"], "reason": "invalid_or_missing_ticker"})
            continue
        if not row["company_name"]:
            removed.append({"ticker": ticker, "company_name": "", "reason": "missing_company_name"})
            continue
        if ticker in seen:
            removed.append({"ticker": ticker, "company_name": row["company_name"], "reason": "duplicate_ticker"})
            continue
        seen.add(ticker)
        kept.append(row)
    return kept, removed


_NAME_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "plc", "sa", "se", "ag", "nv",
    "ltd", "limited", "holdings", "holding", "group", "spa", "the", "adr", "international",
}


def company_key(name: Any) -> str:
    """Normalized company name, so one company listed under two tickers matches.

    "ABB Ltd (ADR)" and "ABB" both become "abb"; "Eaton Corporation plc" and "Eaton"
    both become "eaton". Different companies such as Siemens and Siemens Energy stay apart.
    """
    text = re.sub(r"[^a-z0-9 ]+", " ", str(name or "").casefold().replace("s.p.a.", "spa"))
    words = [word for word in text.split() if word not in _NAME_SUFFIXES]
    return " ".join(words)


def ticker_identities(member_lists: dict[str, list[dict[str, Any]]]) -> dict[str, str]:
    """Ticker -> identity. Tickers whose company names normalize the same share an identity."""
    parent: dict[str, str] = {}

    def find(node: str) -> str:
        while parent.setdefault(node, node) != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for rows in member_lists.values():
        for row in rows:
            ticker = _ticker(row.get("ticker"))
            if not ticker:
                continue
            find("t:" + ticker)
            key = company_key(row.get("company_name"))
            if key:
                parent[find("t:" + ticker)] = find("n:" + key)
    return {node[2:]: find(node) for node in list(parent) if node.startswith("t:")}


def draft_overlap(member_lists: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """How alike the researchers' lists are: shared companies / all companies, per pair and on average.

    Companies are matched across tickers by name, as in agreement counting. Lower means the
    researchers covered more different ground.
    """
    identity = ticker_identities(member_lists)
    sets = {
        label: {identity[_ticker(row.get("ticker"))] for row in rows if _ticker(row.get("ticker"))}
        for label, rows in member_lists.items()
    }
    labels = sorted(sets)
    pairs: dict[str, float] = {}
    for i, left in enumerate(labels):
        for right in labels[i + 1:]:
            union = sets[left] | sets[right]
            pairs[f"{left}|{right}"] = round(len(sets[left] & sets[right]) / len(union), 4) if union else 0.0
    average = round(sum(pairs.values()) / len(pairs), 4) if pairs else 0.0
    return {"pairs": pairs, "average": average}


def count_agreement(member_lists: dict[str, list[dict[str, Any]]]) -> dict[str, list[str]]:
    """Ticker -> sorted member labels that named that company (under any of its tickers)."""
    identity = ticker_identities(member_lists)
    by_identity: dict[str, set[str]] = {}
    for label, rows in member_lists.items():
        for row in rows:
            ticker = _ticker(row.get("ticker"))
            if ticker:
                by_identity.setdefault(identity[ticker], set()).add(label)
    return {ticker: sorted(by_identity[ident]) for ticker, ident in identity.items()}


class ResearchCouncil:
    """An RCE provider made of researcher agents and a referee agent."""

    provider_name = COUNCIL_PROVIDER_NAME

    def __init__(
        self,
        members: list[CouncilAgent],
        referee: CouncilAgent,
        config: CouncilConfig | None = None,
        clock: Callable[[], float] | None = None,
        progress: Callable[[str], None] | None = None,
    ):
        if len(members) < MIN_SUCCESSFUL_MEMBERS:
            raise ValueError(f"A council needs at least {MIN_SUCCESSFUL_MEMBERS} researcher agents.")
        labels = [member.label for member in members]
        if len(set(labels)) != len(labels):
            raise ValueError("Council member labels must be unique.")
        self.members = list(members)
        self.referee = referee
        self.config = config or CouncilConfig()
        self._clock = clock
        # Optional live status lines ("[draft] claude done (110s)"); scripts print them.
        self.progress = progress

    @property
    def model_name(self) -> str:
        mode = "" if self.config.critique_enabled else "|no-critique"
        if any(getattr(member, "lens", None) for member in self.members):
            mode += "|lenses"
        # Full identity (council version, every seat's model, the referee's model, the variant),
        # so benchmark runs of different setups can never be confused, even under one label.
        roster = "+".join(f"{member.label}={member.model_name}" for member in self.members)
        return f"{COUNCIL_VERSION}:{roster}>referee={self.referee.model_name}{mode}"

    # -- helpers --------------------------------------------------------------------
    def _say(self, message: str) -> None:
        if self.progress is not None:
            try:
                self.progress(message)
            except Exception:  # noqa: BLE001 - status output must never break a run
                pass

    def _now(self) -> float:
        if self._clock is not None:
            return self._clock()
        from time import perf_counter

        return perf_counter()

    def _map(
        self, fn: Callable[[Any], Any], items: list[Any], stage: str = "step"
    ) -> list[tuple[Any, Exception | None]]:
        if items:
            self._say(f"[{stage}] started: {', '.join(getattr(i, 'label', '?') for i in items)}")

        def safe(item: Any) -> tuple[Any, Exception | None]:
            started = self._now()
            label = getattr(item, "label", "?")
            try:
                result = fn(item)
            except Exception as error:  # noqa: BLE001 - every failure is recorded
                self._say(f"[{stage}] {label} failed after {self._now() - started:.0f}s: {error}")
                return None, error
            self._say(f"[{stage}] {label} done ({self._now() - started:.0f}s)")
            return result, None

        if not self.config.parallel or len(items) <= 1:
            return [safe(item) for item in items]
        with ThreadPoolExecutor(max_workers=len(items)) as pool:
            return list(pool.map(safe, items))

    @staticmethod
    def _add_cost(ledger: dict[str, Any], record: dict[str, Any]) -> None:
        ledger["calls"].append(record)
        cost = record.get("cost_usd")
        if isinstance(cost, (int, float)):
            ledger["total_cost_usd"] = round(ledger["total_cost_usd"] + float(cost), 6)
        else:
            ledger["cost_complete"] = False
        ledger["total_usage"]["input_tokens"] += int(record.get("input_tokens") or 0)
        ledger["total_usage"]["output_tokens"] += int(record.get("output_tokens") or 0)
        ledger["total_usage"]["reasoning_tokens"] += int(record.get("reasoning_tokens") or 0)

    # Stage cost as a share of the researchers' own first-draft costs. Calibrated on the
    # Dec 9 and Dec 15 live runs (critique 11-21%, revision 16-35% of the same researcher's
    # draft; referee 46-49% of the largest draft), with a safety margin.
    STAGE_COST_SHARE = {"critique": 0.25, "revision": 0.45, "referee": 0.60}

    def _draft_costs(self, ledger: dict[str, Any]) -> dict[str, float]:
        return {
            str(c.get("member")): float(c.get("cost_usd") or 0.0)
            for c in ledger["calls"] if c.get("role") == "draft"
        }

    def _budget_stop(self, ledger: dict[str, Any], stage: str, members: list[str] | None = None) -> str | None:
        """Soft cost stop, checked before each stage starts. Returns a stop reason or None.

        This is NOT a hard ceiling: calls already running finish and are paid for, and the
        projection is an estimate, so a run can still end above max_cost_usd. The hard
        ceiling is the spending limit on the OpenRouter key.
        - Spent already at or over the limit: stop.
        - Any earlier call's cost unknown: stop, because the limit can't be checked.
        - Spent + projected stage cost over the limit: stop. Projection = STAGE_COST_SHARE x
          the first-draft cost of each researcher in the stage (referee: x the largest draft).
        """
        spent = ledger["total_cost_usd"]
        drafts = self._draft_costs(ledger)
        share = self.STAGE_COST_SHARE[stage]
        if stage == "referee":
            projected = share * max(drafts.values(), default=0.0)
        else:
            projected = share * sum(drafts.get(label, 0.0) for label in (members or drafts))
        projected = round(projected, 6)
        check = {"before": stage, "spent_usd": spent, "projected_stage_usd": projected,
                 "limit_usd": self.config.max_cost_usd}
        if spent >= self.config.max_cost_usd:
            reason = f"cost_cap_reached_before_{stage}"
        elif not ledger["cost_complete"]:
            reason = f"cost_unknown_before_{stage}"
        elif spent + projected > self.config.max_cost_usd:
            reason = f"cost_cap_projected_before_{stage}"
        else:
            reason = None
        ledger.setdefault("budget_checks", []).append({**check, "stopped": reason})
        return reason

    # -- protocol -------------------------------------------------------------------
    supports_context_aware_enrichment = False

    def interpret(self, request: ResearchConversationRequest) -> ResearchConversationResponse:
        from src.research_conversation.openai_provider import RCE_CONTEXT_AWARE_ENRICHMENT_PROMPT_VERSION
        from src.research_conversation.openrouter_provider import _unsupported_request_response

        if request.prompt_version == RCE_CONTEXT_AWARE_ENRICHMENT_PROMPT_VERSION:
            # The council merges standard research lists; it does not build the Launchpad's
            # enrichment answer (per-company discovery lenses and evidence). Say so plainly.
            return _unsupported_request_response(self.provider_name, self.model_name, request)
        ledger: dict[str, Any] = {
            "version": COUNCIL_VERSION,
            "question": request.original_question,
            "members": [{"label": m.label, "model": m.model_name} for m in self.members],
            "referee": {"label": self.referee.label, "model": self.referee.model_name},
            "critique_enabled": self.config.critique_enabled,
            "lenses": {m.label: m.lens for m in self.members if getattr(m, "lens", None)} or None,
            "max_cost_usd": self.config.max_cost_usd,
            "stages": [],
            "calls": [],
            "stop_reasons": [],
            "warnings": [],
            "total_cost_usd": 0.0,
            "cost_complete": True,
            "total_usage": {"input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0},
        }
        try:
            structured = self._run(request, ledger)
            errors: list[str] = []
        except CouncilError as error:
            structured = empty_research_conversation_structure(request.original_question)
            errors = [str(error)]
        return self._response(request, structured, ledger, errors)

    # -- the council ----------------------------------------------------------------
    def _run(self, request: ResearchConversationRequest, ledger: dict[str, Any]) -> dict[str, Any]:
        # 1. Draft: every researcher answers on its own.
        drafts: dict[str, ResearchConversationResponse] = {}
        draft_lists: dict[str, list[dict[str, Any]]] = {}
        results = self._map(lambda member: member.interpret(request), self.members, "draft")
        stage = {"stage": "draft", "members": {}}
        for member, (response, error) in zip(self.members, results):
            if response is not None:
                for record in (response.raw_response or {}).get("call_records", []) if isinstance(response.raw_response, dict) else []:
                    self._add_cost(ledger, {**record, "role": "draft", "member": member.label})
            candidates = (
                response.structured_response.get("candidate_securities")
                if response is not None and isinstance(response.structured_response, dict)
                else None
            )
            problem = (
                f"{type(error).__name__}: {error}" if error is not None
                else "; ".join(response.errors) if response is not None and response.has_errors
                else None if isinstance(candidates, list) and candidates
                else "returned no candidates"
            )
            if problem:
                stage["members"][member.label] = {"status": "failed", "error": problem}
                ledger["warnings"].append(f"Researcher {member.label} draft failed: {problem}")
                continue
            drafts[member.label] = response
            draft_lists[member.label] = [_normalize_candidate(row) for row in candidates if isinstance(row, dict)]
            stage["members"][member.label] = {
                "status": "ok",
                "candidate_count": len(draft_lists[member.label]),
                "candidates": _compact(draft_lists[member.label]),
            }
        ledger["stages"].append(stage)
        if len(drafts) < MIN_SUCCESSFUL_MEMBERS:
            raise CouncilError(
                f"Only {len(drafts)} researcher agent(s) produced a list; at least {MIN_SUCCESSFUL_MEMBERS} are required."
            )
        active = [member for member in self.members if member.label in drafts]
        final_lists = {label: list(rows) for label, rows in draft_lists.items()}
        # Agreement before anyone has seen another list: the honest confidence signal.
        checked_drafts = {label: fact_check_candidates(rows)[0] for label, rows in draft_lists.items()}
        independent = count_agreement(checked_drafts)
        ledger["independent_agreement"] = independent
        ledger["draft_overlap"] = draft_overlap(checked_drafts)
        self._say(f"[draft] overlap between researchers: {ledger['draft_overlap']['average']:.0%}")

        # 2-3. Critique round, then each researcher fixes its own list once.
        if not self.config.critique_enabled:
            ledger["stop_reasons"].append("critique_disabled")
        elif stop := self._budget_stop(ledger, "critique", [m.label for m in active]):
            ledger["stop_reasons"].append(stop)
        else:
            feedback = self._critique(request, active, draft_lists, ledger)
            revisers = [m.label for m in active if any(i["remove"] or i["add"] for i in feedback.get(m.label, []))]
            if not revisers:
                ledger["stop_reasons"].append("critique_suggested_no_changes")
            elif stop := self._budget_stop(ledger, "revision", revisers):
                ledger["stop_reasons"].append(stop)
            else:
                final_lists = self._revise(request, active, draft_lists, feedback, ledger)

        # 4. Fact-check (rules, not AI).
        checked: dict[str, list[dict[str, Any]]] = {}
        fact_stage = {"stage": "fact_check", "rule_version": "council-fact-check-v0.1", "members": {}}
        for label, rows in final_lists.items():
            kept, removed = fact_check_candidates(rows)
            checked[label] = kept
            fact_stage["members"][label] = {"kept": len(kept), "removed": removed}
        ledger["stages"].append(fact_stage)

        # 5. Agreement, counted by code.
        agreement = count_agreement(checked)
        ledger["agreement"] = agreement
        if not agreement:
            raise CouncilError("No candidates survived the fact-check.")

        # 6. Referee.
        if stop := self._budget_stop(ledger, "referee"):
            ledger["stop_reasons"].append(stop)
            if stop.startswith("cost_unknown"):
                raise CouncilError(
                    "The cost of an earlier call is unknown, so the cost limit can't be checked; "
                    "run stopped before the referee."
                )
            raise CouncilError(
                f"Cost cap of ${self.config.max_cost_usd:.2f} reached or would be exceeded by the referee "
                f"(spent ${ledger['total_cost_usd']:.4f}); run stopped before the referee."
            )
        final = self._referee(request, checked, agreement, independent, ledger)

        primary = drafts[active[0].label]
        structured = copy.deepcopy(primary.structured_response)
        structured["candidate_securities"] = final
        universe = structured.get("proposed_research_universe")
        if isinstance(universe, dict):
            universe["candidate_securities"] = final
        presentation = structured.get("user_presentation")
        if isinstance(presentation, dict) and isinstance(presentation.get("companies_to_start_with"), list):
            presentation["companies_to_start_with"] = final
        structured = validate_rce_candidate_entities(structured)
        structured["provider_verification_marker"] = LIVE_COUNCIL_VERIFICATION_MARKER
        structured["council"] = {
            "version": COUNCIL_VERSION,
            "interpretation_source": active[0].label,
            "members": ledger["members"],
            "referee": ledger["referee"],
            "agreement": agreement,
            "independent_agreement": independent,
            "draft_overlap": ledger.get("draft_overlap"),
            "lenses": ledger.get("lenses"),
            "tier_counts": {tier: sum(1 for row in final if row.get("council_tier") == tier) for tier in COUNCIL_TIERS},
            "start_here": [row["ticker"] for row in final if row.get("start_here")],
            "unresolved_disagreements": ledger.get("unresolved_disagreements", []),
            "referee_summary": ledger.get("referee_summary", ""),
            "stop_reasons": ledger["stop_reasons"],
            "warnings": ledger["warnings"],
            "total_cost_usd": ledger["total_cost_usd"],
            "cost_complete": ledger["cost_complete"],
        }
        return structured

    def _critique(
        self,
        request: ResearchConversationRequest,
        active: list[CouncilAgent],
        draft_lists: dict[str, list[dict[str, Any]]],
        ledger: dict[str, Any],
    ) -> dict[str, list[dict[str, Any]]]:
        def critique(member: CouncilAgent) -> tuple[dict[str, Any], Any]:
            others = {label: _compact(rows) for label, rows in draft_lists.items() if label != member.label}
            payload: dict[str, Any] = {"research_question": request.original_question, "other_members_lists": others}
            if getattr(member, "lens", None):
                payload["your_lens"] = member.lens
                payload["note"] = (
                    "Each member answered with a different lens. Judge their lists on whether the companies "
                    "belong in the research question, not on whether they match your own lens."
                )
                payload["review_as_skeptic"] = SKEPTIC_REVIEW
            user = json.dumps(payload)
            return member.complete_json(CRITIC_SYSTEM_PROMPT, user, role="critique")

        feedback: dict[str, list[dict[str, Any]]] = {member.label: [] for member in active}
        stage = {"stage": "critique", "members": {}}
        for member, (result, error) in zip(active, self._map(critique, active, "critique")):
            if error is not None:
                record = getattr(error, "record", None)
                stage["members"][member.label] = {"status": "failed", "error": f"{type(error).__name__}: {error}"}
                ledger["warnings"].append(f"Researcher {member.label} critique failed: {error}")
                if record is not None:
                    self._add_cost(ledger, {**_record_dict(record), "member": member.label})
                continue
            parsed, record = result
            self._add_cost(ledger, {**_record_dict(record), "member": member.label})
            reviews = parsed.get("reviews") if isinstance(parsed.get("reviews"), list) else []
            given = []
            for review in reviews:
                if not isinstance(review, dict):
                    continue
                target = str(review.get("member") or "")
                if target not in feedback or target == member.label:
                    continue
                removes = [r for r in review.get("remove") or [] if isinstance(r, dict) and r.get("ticker") and r.get("reason")]
                adds = [a for a in review.get("add") or [] if isinstance(a, dict) and a.get("ticker") and a.get("reason")]
                item = {
                    "from": member.label,
                    "remove": removes[:MAX_CRITIQUE_ITEMS],
                    "add": adds[:MAX_CRITIQUE_ITEMS],
                }
                trimmed = max(0, len(removes) - MAX_CRITIQUE_ITEMS) + max(0, len(adds) - MAX_CRITIQUE_ITEMS)
                if trimmed:
                    ledger["warnings"].append(
                        f"Researcher {member.label} suggested {trimmed} more change(s) to {target}'s list than the cap of "
                        f"{MAX_CRITIQUE_ITEMS} adds and {MAX_CRITIQUE_ITEMS} removes; the extras were dropped."
                    )
                feedback[target].append(item)
                given.append({"to": target, "remove": len(item["remove"]), "add": len(item["add"])})
            stage["members"][member.label] = {"status": "ok", "reviews": given}
        stage["feedback"] = feedback
        ledger["stages"].append(stage)
        return feedback

    def _revise(
        self,
        request: ResearchConversationRequest,
        active: list[CouncilAgent],
        draft_lists: dict[str, list[dict[str, Any]]],
        feedback: dict[str, list[dict[str, Any]]],
        ledger: dict[str, Any],
    ) -> dict[str, list[dict[str, Any]]]:
        to_revise = [m for m in active if any(i["remove"] or i["add"] for i in feedback.get(m.label, []))]

        def revise(member: CouncilAgent) -> tuple[dict[str, Any], Any]:
            user = json.dumps({
                "research_question": request.original_question,
                "your_current_list": _compact(draft_lists[member.label]),
                "feedback_from_other_members": feedback[member.label],
            })
            return member.complete_json(REVISER_SYSTEM_PROMPT, user, role="revise")

        final_lists = {label: list(rows) for label, rows in draft_lists.items()}
        stage = {"stage": "revise", "members": {}}
        for member in active:
            if member not in to_revise:
                stage["members"][member.label] = {"status": "unchanged", "reason": "no_feedback"}
        for member, (result, error) in zip(to_revise, self._map(revise, to_revise, "revise")):
            if error is not None:
                record = getattr(error, "record", None)
                if record is not None:
                    self._add_cost(ledger, {**_record_dict(record), "member": member.label})
                stage["members"][member.label] = {"status": "failed_kept_draft", "error": f"{type(error).__name__}: {error}"}
                ledger["warnings"].append(f"Researcher {member.label} revision failed; its draft list was kept.")
                continue
            parsed, record = result
            self._add_cost(ledger, {**_record_dict(record), "member": member.label})
            rows = parsed.get("candidate_securities")
            if not isinstance(rows, list) or not rows:
                stage["members"][member.label] = {"status": "failed_kept_draft", "error": "revision returned no list"}
                ledger["warnings"].append(f"Researcher {member.label} revision returned no list; its draft list was kept.")
                continue
            revised = [_normalize_candidate(row) for row in rows if isinstance(row, dict)]
            before = {_ticker(r.get("ticker")) for r in draft_lists[member.label]}
            after = {_ticker(r.get("ticker")) for r in revised}
            final_lists[member.label] = revised
            stage["members"][member.label] = {
                "status": "revised",
                "added": sorted(after - before),
                "removed": sorted(before - after),
                "accepted": parsed.get("accepted") if isinstance(parsed.get("accepted"), list) else [],
                "rejected": parsed.get("rejected") if isinstance(parsed.get("rejected"), list) else [],
            }
        ledger["stages"].append(stage)
        return final_lists

    def _referee(
        self,
        request: ResearchConversationRequest,
        checked: dict[str, list[dict[str, Any]]],
        agreement: dict[str, list[str]],
        independent: dict[str, list[str]],
        ledger: dict[str, Any],
    ) -> list[dict[str, Any]]:
        member_count = len(checked)
        user = json.dumps({
            "research_question": request.original_question,
            "member_lists": {label: _compact(rows) for label, rows in checked.items()},
            **({"member_lenses": ledger["lenses"]} if ledger.get("lenses") else {}),
            "agreement_counts": {
                t: {
                    "independent": f"{len(independent.get(t, []))} of {member_count}",
                    "after_critique": f"{len(labels)} of {member_count}",
                }
                for t, labels in agreement.items()
            },
        })
        self._say(f"[referee] started: {self.referee.label} judging {len(agreement)} tickers")
        started = self._now()
        try:
            parsed, record = self.referee.complete_json(REFEREE_SYSTEM_PROMPT, user, role="referee")
            self._say(f"[referee] done ({self._now() - started:.0f}s)")
        except Exception as error:  # noqa: BLE001
            record = getattr(error, "record", None)
            if record is not None:
                self._add_cost(ledger, {**_record_dict(record), "member": f"referee:{self.referee.label}"})
            raise CouncilError(f"Referee agent failed: {type(error).__name__}: {error}") from error
        self._add_cost(ledger, {**_record_dict(record), "member": f"referee:{self.referee.label}"})

        by_ticker: dict[str, dict[str, Any]] = {}
        for rows in checked.values():
            for row in rows:
                by_ticker.setdefault(row["ticker"], row)
        final: list[dict[str, Any]] = []
        invented: list[str] = []
        missing_tier: list[str] = []
        identity = ticker_identities(checked)
        seen_identities: set[str] = set()
        seen: set[str] = set()
        for raw in parsed.get("ranked_candidates") or []:
            if not isinstance(raw, dict):
                continue
            ticker = _ticker(raw.get("ticker"))
            if ticker not in agreement:
                invented.append(ticker or "(blank)")
                continue
            if identity[ticker] in seen_identities:
                continue
            seen_identities.add(identity[ticker])
            seen.add(ticker)
            source = by_ticker[ticker]
            row = _normalize_candidate({**source, **{k: v for k, v in raw.items() if v not in (None, "")}})
            row["ticker"] = ticker
            tier = str(raw.get("tier") or "").strip().casefold()
            if tier not in COUNCIL_TIERS:
                missing_tier.append(ticker)
                tier = "optional"
            row["council_tier"] = tier
            row["start_here"] = raw.get("start_here") is True
            row["agreed_by"] = agreement[ticker]
            row["agreement_count"] = len(agreement[ticker])
            row["agreement_label"] = f"{len(agreement[ticker])} of {member_count}"
            row["independent_agreed_by"] = independent.get(ticker, [])
            row["independent_agreement_count"] = len(independent.get(ticker, []))
            row["independent_agreement_label"] = f"{len(independent.get(ticker, []))} of {member_count}"
            if row["agreement_count"] == 1:
                row["council_flag"] = "named_by_one_member"
            final.append(row)
        # Tiers first (core, adjacent, optional), the referee's order within each tier.
        final.sort(key=lambda row: COUNCIL_TIERS.index(row["council_tier"]))
        if len(final) > self.config.max_final:
            cut = [row["ticker"] for row in final[self.config.max_final:]]
            final = final[: self.config.max_final]
            ledger["warnings"].append(
                f"Referee kept {len(final) + len(cut)} companies; only the first {self.config.max_final} "
                "(by tier, then the referee's order) were kept. Cut: " + ", ".join(cut)
            )
        starred = 0
        for position, row in enumerate(final, start=1):
            row["council_rank"] = position
            if row["start_here"]:
                starred += 1
                if starred > MAX_START_HERE:
                    row["start_here"] = False
        if starred > MAX_START_HERE:
            ledger["warnings"].append(
                f"Referee marked {starred} companies as start_here; only the first {MAX_START_HERE} were kept."
            )
        if missing_tier:
            ledger["warnings"].append(
                "Referee gave no valid tier for: " + ", ".join(missing_tier) + "; they were placed in optional."
            )
        if invented:
            ledger["warnings"].append(
                "Referee proposed companies no researcher named; they were removed: " + ", ".join(invented)
            )
        omitted_by_identity: dict[str, str] = {}
        for t, labels in agreement.items():
            if len(labels) == member_count and identity[t] not in seen_identities:
                omitted_by_identity.setdefault(identity[t], t)
        omitted_unanimous = sorted(omitted_by_identity.values())
        if omitted_unanimous:
            ledger["warnings"].append(
                "Referee left out companies every researcher named: " + ", ".join(omitted_unanimous)
            )
        if not final:
            raise CouncilError("Referee returned no usable candidates.")
        disagreements = parsed.get("unresolved_disagreements")
        ledger["unresolved_disagreements"] = disagreements if isinstance(disagreements, list) else []
        ledger["referee_summary"] = str(parsed.get("summary") or "")
        ledger["stages"].append({
            "stage": "referee",
            "kept": len(final),
            "left_out": sorted(t for t in agreement if identity[t] not in seen_identities),
            "tier_counts": {tier: sum(1 for row in final if row["council_tier"] == tier) for tier in COUNCIL_TIERS},
            "removed_invented": invented,
            "omitted_unanimous": omitted_unanimous,
        })
        return final

    def _response(
        self,
        request: ResearchConversationRequest,
        structured: dict[str, Any],
        ledger: dict[str, Any],
        errors: list[str],
    ) -> ResearchConversationResponse:
        raw_response = {
            "usage": dict(ledger["total_usage"]),
            "estimated_cost_usd": ledger["total_cost_usd"] if ledger["cost_complete"] else None,
            "estimated_cost_usd_partial": ledger["total_cost_usd"],
            "council_record": ledger,
        }
        response = ResearchConversationResponse(
            metadata=ProviderMetadata(
                provider_name=self.provider_name,
                model_name=self.model_name,
                prompt_version=request.prompt_version,
                request_timestamp=request.request_timestamp,
                response_timestamp=utc_now(),
                raw_candidate_count=rce_candidate_count(structured),
                parser_mode=RCE_PARSER_MODE,
                schema_version=RCE_SCHEMA_VERSION,
                provider_error_type="CouncilError" if errors else None,
                provider_error_message="; ".join(errors) if errors else None,
            ),
            structured_response=structured,
            confidence=structured.get("confidence"),
            raw_response=raw_response,
            errors=errors,
            warnings=list(ledger["warnings"]),
        )
        return with_rce_diagnostics(response)


def build_default_council(
    api_key: str | None,
    *,
    critique_enabled: bool = True,
    referee_model: str | None = None,
    max_cost_usd: float = DEFAULT_COUNCIL_MAX_COST_USD,
    member_models: dict[str, str] | None = None,
    client: Any | None = None,
    progress: Callable[[str], None] | None = None,
    lenses: bool = False,
) -> ResearchCouncil:
    """Claude + GPT + DeepSeek researchers through OpenRouter, Claude Sonnet referee by default."""
    from src.research_conversation.openrouter_provider import (
        COUNCIL_MEMBER_MODELS,
        OpenRouterResearchConversationProvider,
    )

    models = member_models or COUNCIL_MEMBER_MODELS
    members = [
        OpenRouterResearchConversationProvider(
            model, api_key=api_key, client=client, label=label,
            lens=COUNCIL_LENSES.get(label) if lenses else None,
        )
        for label, model in models.items()
    ]
    referee_id = referee_model or COUNCIL_MEMBER_MODELS["claude"]
    referee = OpenRouterResearchConversationProvider(
        referee_id, api_key=api_key, client=client, label=referee_id.split("/")[-1]
    )
    return ResearchCouncil(
        members,
        referee,
        CouncilConfig(critique_enabled=critique_enabled, max_cost_usd=max_cost_usd),
        progress=progress,
    )
