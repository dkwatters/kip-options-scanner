"""User-centered Streamlit renderer for the canonical Research Universe model."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from typing import Callable

import pandas as pd
import streamlit as st

from src.navigation import request_navigation
from src.research_universe import (
    CandidateDisposition,
    IdentityStatus,
    ResearchUniverse,
    ResearchUniverseReviewService,
    UniverseState,
    trusted_promotion_reference,
)
from src.research_universe_repository import research_universe_repository_from_env
from src.research_universe_input import ResearchUniverseInputService, configured_research_universe_input_service
from src.research_universe_analysis import (
    AnalysisLedgerEntry,
    AnalysisMemberStatus,
    ResearchUniverseAnalysisRun,
    execute_research_universe_analysis,
    preflight_research_universe,
)
from src.research_universe_diagnostics import ResearchUniverseDiagnosticStore
from src.technical_observation_service import configured_technical_observation_repositories
from src.tradier_client import TradierClient
from src.universe_analysis_snapshot_builder import build_membership_digest
from src.universe_analysis_snapshot_repository import (
    universe_analysis_snapshot_repository_from_env,
)
from src.universe_analysis_snapshot_service import (
    persist_completed_universe_analysis_snapshot,
)

GENERAL_USER_MODE = "general_user"
CURATOR_MODE = "curator"


class _UnavailableMarketDataClient:
    def __init__(self, error: Exception):
        self.error = error

    def get_price_history(self, *args, **kwargs):
        raise self.error


@dataclass(frozen=True, slots=True)
class ReviewRow:
    matching_key: str
    included: bool
    company: str
    ticker: str
    starting_company: bool
    rce_suggestion: bool
    disposition: str
    rank: int | None


def review_rows(universe: ResearchUniverse) -> tuple[ReviewRow, ...]:
    return tuple(ReviewRow(
        row.normalized_matching_key,
        row.disposition == CandidateDisposition.INCLUDED,
        row.company_name,
        row.ticker_or_identifier or "—",
        row.in_starting_companies,
        row.in_rce_suggestions,
        row.disposition.value,
        row.rce_rank,
    ) for row in universe.candidates)


def curator_diagnostics_visible(mode: str) -> bool:
    return mode == CURATOR_MODE


def _company_table(rows) -> pd.DataFrame:
    return pd.DataFrame([{
        "Company": row.company_name,
        "Ticker or identifier": row.ticker_or_identifier or "Unresolved",
        "Status": "Ready" if row.identity_status == IdentityStatus.RESOLVED else "Identity unresolved",
    } for row in rows])


def _suggestion_selection_key(key_prefix: str, suggestions) -> str:
    """Identify selection state by both its generation and ordered candidates."""
    generation = st.session_state.get(f"{key_prefix}_suggestion_selection_generation", 0)
    identity = "\0".join(row.normalized_matching_key for row in suggestions)
    fingerprint = sha256(identity.encode("utf-8")).hexdigest()[:12]
    return f"{key_prefix}_suggestions_{generation}_{fingerprint}"


def _selected_suggestions(suggestions, selected_rows) -> tuple:
    """Resolve one selection snapshot without partially applying stale indexes."""
    indexes = tuple(selected_rows)
    if any(
        isinstance(index, bool) or not isinstance(index, int) or index < 0 or index >= len(suggestions)
        for index in indexes
    ):
        return ()
    return tuple(suggestions[index] for index in indexes)


def _invalidate_suggestion_selection(key_prefix: str) -> None:
    generation_key = f"{key_prefix}_suggestion_selection_generation"
    st.session_state[generation_key] = st.session_state.get(generation_key, 0) + 1


def candidate_identity_validation_status(candidate) -> str | None:
    """Read new validation metadata while preserving legacy RCE compatibility."""
    metadata = candidate.rce_metadata
    validation = metadata.get("candidate_identity_validation", {})
    status = (
        validation.get("validation_status")
        if isinstance(validation, dict) else None
    )
    status = status or metadata.get("identity_validation_status")
    if status:
        return str(status)
    legacy = metadata.get("validation_status")
    if legacy:
        return "valid" if legacy == "valid" else "unresolved"
    return None


def candidate_promotion_eligible(candidate) -> bool:
    status = candidate_identity_validation_status(candidate)
    return status is None or status in {"valid", "corrected"}


def promote_suggested_candidate(
    universe: ResearchUniverse,
    matching_key: str,
    input_service: ResearchUniverseInputService,
) -> ResearchUniverse:
    """Include a suggestion, validating its supplied ticker through the manual path."""
    review_service = ResearchUniverseReviewService()
    candidate = next(
        (row for row in universe.candidates if row.normalized_matching_key == matching_key),
        None,
    )
    if candidate and not candidate_promotion_eligible(candidate):
        return universe
    if candidate is None or not candidate.in_rce_suggestions or not candidate.ticker_or_identifier:
        return review_service.revise(
            universe, dispositions={matching_key: CandidateDisposition.INCLUDED.value},
        )
    known_records = tuple(
        record for row in universe.candidates for record in row.source_records
    )
    _, promoted_records = input_service.resolve(
        candidate.ticker_or_identifier,
        source_reference=f"session:{universe.universe_id}:suggestion-promotion",
        known_records=known_records,
    )
    candidate_identity = candidate.rce_metadata.get("candidate_identity")
    promotion_validation_result = (
        candidate_identity_validation_status(candidate) or "valid"
    )
    original_records = tuple(
        record for record in candidate.source_records
        if record.source.value == "rce_generated"
        and record.metadata.get("candidate_identity") == candidate_identity
        and record.source_reference
    )
    promoted_records = tuple(
        replace(
            record,
            company_name=(
                candidate.company_name
                if record.identity_status != IdentityStatus.RESOLVED
                else record.company_name
            ),
            original_input=(
                candidate.original_input or candidate.company_name
                if record.identity_status != IdentityStatus.RESOLVED
                else record.original_input
            ),
            metadata={
                **dict(record.metadata),
                "identity_validation_status": (
                    promotion_validation_result
                    if record.identity_status == IdentityStatus.RESOLVED
                    else "unresolved"
                ),
                "candidate_identity_validation": candidate.rce_metadata.get(
                    "candidate_identity_validation", {}
                ),
                "membership_provenance": [
                    *candidate.rce_metadata.get("membership_provenance", []),
                    {
                        "source": "promoted_candidate",
                        "source_identity": candidate.rce_metadata.get("candidate_identity"),
                        "source_reference": record.source_reference,
                    },
                ],
                "discovery_lenses": candidate.rce_metadata.get("discovery_lenses", []),
                "evidence_references": candidate.rce_metadata.get("evidence_references", []),
                "candidate_identity": candidate.rce_metadata.get("candidate_identity"),
                **(
                    {
                        "trusted_promotion_reference": trusted_promotion_reference(
                            original_records[0],
                            replace(
                                record,
                                metadata={
                                    **dict(record.metadata),
                                    "identity_validation_status": (
                                        promotion_validation_result
                                    ),
                                },
                            ),
                            candidate_identity=str(candidate_identity),
                            validation_result=promotion_validation_result,
                        )
                    }
                    if len(original_records) == 1
                    and candidate.rce_metadata.get("candidate_identity")
                    else {}
                ),
            },
        )
        for record in promoted_records
    )
    if promoted_records:
        return review_service.revise(
            universe, additional_starting_companies=promoted_records,
        )
    return review_service.revise(
        universe, dispositions={matching_key: CandidateDisposition.INCLUDED.value},
    )


def render_research_universe_review(
    universe: ResearchUniverse,
    *,
    mode: str = GENERAL_USER_MODE,
    on_disposition: Callable[[str, str], None] | None = None,
    on_add_manual: Callable[[str], None] | None = None,
    on_analyze_universe: Callable[[], None] | None = None,
    preflight=None,
    on_continue_analysis: Callable[[], None] | None = None,
    on_open_saved_analysis: Callable[[], None] | None = None,
    on_rename: Callable[[str], None] | None = None,
    analyze_company: Callable[[str], None] | None = None,
    key_prefix: str = "research_universe",
) -> None:
    st.caption("Research Universe")
    heading, rename = st.columns([6, 1], vertical_alignment="center")
    heading.title(universe.title or "Untitled Research Universe")
    if on_rename is not None:
        with rename.popover("Rename", icon=":material/edit:"):
            with st.form(f"{key_prefix}_rename", border=False):
                new_title = st.text_input(
                    "Research Universe name", value=universe.title, max_chars=120,
                )
                if st.form_submit_button("Save name", type="primary"):
                    cleaned = new_title.strip()
                    if cleaned:
                        on_rename(cleaned)
                        st.rerun()

    handoff = universe.downstream_handoff()
    current = universe.approved_membership
    suggestions = tuple(
        row for row in universe.candidates
        if row.in_rce_suggestions and row.disposition == CandidateDisposition.PENDING
    )
    question_column, action_column = st.columns([3, 1], vertical_alignment="center")
    question_column.write(universe.research_question or "No original question was recorded.")
    with action_column:
        if st.button(
            f"Analyze universe ({handoff.total_member_count} included)", type="primary",
            disabled=handoff.total_member_count == 0, width="stretch",
            key=f"{key_prefix}_analyze_all",
        ) and on_analyze_universe:
            on_analyze_universe()
        if on_open_saved_analysis and st.button("Open saved analysis", width="stretch", key=f"{key_prefix}_open_saved"):
            on_open_saved_analysis()
    if universe.provenance.get("provider_error"):
        st.warning("Live discovery was unavailable. You can still review saved suggestions or add tickers.")

    if preflight is not None:
        st.subheader("Confirm analysis")
        st.write(f"{preflight.handoff.total_member_count} universe members")
        st.write(f"{len(preflight.analyzable_tickers)} ready for analysis")
        st.write(f"{len(preflight.blocked)} needs attention")
        for entry in preflight.blocked:
            st.warning(f"{entry.ticker_or_identifier or entry.company_name} — {entry.reason}")
        with st.container(horizontal=True):
            if st.button(
                "Continue with analyzable members", type="primary",
                disabled=not preflight.analyzable_tickers,
                key=f"{key_prefix}_continue_analysis",
            ) and on_continue_analysis:
                on_continue_analysis()
            if st.button("Return to Research Universe", key=f"{key_prefix}_cancel_analysis"):
                st.session_state.pop("active_universe_analysis_preflight", None)
                st.rerun()

    with question_column, st.popover("Add tickers", icon=":material/add:"):
        with st.form(f"{key_prefix}_manual_add", border=False):
            raw = st.text_area(
                "Ticker symbols", placeholder="CRWD, PANW, ZS",
                help="Enter ticker symbols separated by commas.",
                key=f"{key_prefix}_manual_input",
            )
            submitted = st.form_submit_button(
                "Add Companies", disabled=on_add_manual is None,
            )
        if submitted and on_add_manual:
            _invalidate_suggestion_selection(key_prefix)
            on_add_manual(raw)

    member_tab, suggestion_tab = st.tabs([f"Universe members ({len(universe.approved_membership)})", f"Suggested companies ({len(suggestions)})"])
    with member_tab:
        if current:
            member_event = st.dataframe(
                _company_table(current), hide_index=True, on_select="rerun",
                selection_mode="multi-row", key=f"{key_prefix}_current_{universe.version}",
            )
            selected_members = tuple(current[index] for index in member_event.selection.rows)
            if st.button(
                "Remove selected", disabled=not selected_members or on_disposition is None,
                key=f"{key_prefix}_remove",
            ):
                st.session_state[f"{key_prefix}_confirm_remove"] = tuple(
                    row.normalized_matching_key for row in selected_members
                )
            pending_remove = st.session_state.get(f"{key_prefix}_confirm_remove", ())
            if pending_remove:
                st.warning(f"Remove {len(pending_remove)} selected company or companies?")
                with st.container(horizontal=True):
                    if st.button("Confirm removal", type="primary", key=f"{key_prefix}_confirm_remove_action"):
                        for key in pending_remove:
                            on_disposition(key, CandidateDisposition.REJECTED.value)
                        st.session_state.pop(f"{key_prefix}_confirm_remove", None)
                        st.rerun()
                    if st.button("Cancel", key=f"{key_prefix}_cancel_remove"):
                        st.session_state.pop(f"{key_prefix}_confirm_remove", None)
                        st.rerun()
        elif suggestions:
            st.info(
                "We identified companies that may belong in this Research Universe. "
                "Review them below and choose which companies to include."
            )
        else:
            st.caption("Add companies below to establish this Research Universe.")

    with suggestion_tab:
        if suggestions:
            list_column, details_column = st.columns([3, 2])
            table = pd.DataFrame([{
                "Company": row.company_name,
                "Ticker": row.ticker_or_identifier or "Unresolved",
                "Review": "Pending",
            } for row in suggestions])
            bulk_key = _suggestion_selection_key(key_prefix, suggestions)
            with list_column:
                inspection = st.dataframe(
                    table, hide_index=True, on_select="rerun", selection_mode="single-row",
                    key=f"{bulk_key}_inspect", height=min(340, 36 + 35 * len(table)),
                )
                with st.popover("Bulk review", icon=":material/checklist:"):
                    st.caption("Check the companies to act on together.")
                    event = st.dataframe(
                        table, hide_index=True, on_select="rerun", selection_mode="multi-row",
                        key=bulk_key,
                    )
                    selected = _selected_suggestions(suggestions, event.selection.rows)
                    with st.container(horizontal=True):
                        add_clicked = st.button(
                            "Add Selected", type="primary",
                            disabled=not selected or on_disposition is None
                            or any(not candidate_promotion_eligible(row) for row in selected),
                            key=f"{key_prefix}_add_selected",
                        )
                        reject_clicked = st.button(
                            "Reject", disabled=not selected or on_disposition is None,
                            key=f"{key_prefix}_reject_selected",
                        )
                    if add_clicked or reject_clicked:
                        disposition = CandidateDisposition.INCLUDED if add_clicked else CandidateDisposition.REJECTED
                        for row in selected:
                            on_disposition(row.normalized_matching_key, disposition.value)
                        _invalidate_suggestion_selection(key_prefix)
                        st.rerun()
            with details_column.container(border=True, gap="small", key="suggestion-inspection"):
                inspected = _selected_suggestions(suggestions, inspection.selection.rows)
                candidate = inspected[0] if inspected else suggestions[0]
                metadata = candidate.rce_metadata
                with st.container(horizontal=True, gap="small", vertical_alignment="center"):
                    st.subheader(candidate.company_name)
                    st.badge(candidate.ticker_or_identifier or "Unresolved", color="blue")
                st.markdown("**Why it was suggested**")
                st.write(metadata.get("inclusion_rationale") or "No detailed reason is stored for this suggestion.")
                st.markdown("**Evidence to check**")
                evidence = metadata.get("evidence_references", ())
                for reference in evidence:
                    st.caption(str(reference))
                if not evidence:
                    st.caption("No supporting sources were recorded.")
                st.caption("Identity validation: " + (candidate_identity_validation_status(candidate) or "unresolved"))
                with st.container(horizontal=True, gap="small"):
                    include = st.button(
                        "Add to universe", type="primary", key=f"{key_prefix}_include_one",
                        disabled=on_disposition is None or not candidate_promotion_eligible(candidate),
                    )
                    reject = st.button("Reject", key=f"{key_prefix}_reject_one", disabled=on_disposition is None)
                    leave = st.button("Leave pending", type="tertiary", key=f"{key_prefix}_pending_one")
                if include or reject:
                    disposition = CandidateDisposition.INCLUDED if include else CandidateDisposition.REJECTED
                    on_disposition(candidate.normalized_matching_key, disposition.value)
                    _invalidate_suggestion_selection(key_prefix)
                    st.rerun()
                if leave:
                    st.toast(f"{candidate.company_name} is still pending.")
                with st.expander("Discovery and identity details"):
                    st.caption(f"Category or role: {metadata.get('category') or 'Not provided'}")
                    st.caption("Discovery Lenses: " + (", ".join(metadata.get("discovery_lenses", ())) or "Not provided"))
                    st.caption(f"Related seed companies: {len(metadata.get('related_seed_member_identities', ()))}")
                    validation = metadata.get("candidate_identity_validation", {})
                    raw_name = metadata.get("raw_company_name")
                    raw_ticker = metadata.get("raw_ticker_or_identifier")
                    if raw_name or raw_ticker:
                        st.caption(f"Raw identity: {raw_name or 'Not provided'} / {raw_ticker or 'No ticker'}")
                        st.caption(f"Validated identity: {candidate.company_name} / {candidate.ticker_or_identifier or 'Unresolved'}")
                    st.caption("Duplicate status: " + str(metadata.get("duplicate_status") or "not reported").replace("_", " ").capitalize())
                    if validation.get("correction_applied"):
                        st.caption(validation.get("correction_reason") or "Identity correction applied.")
                    if validation.get("unresolved_reason"):
                        st.warning(validation["unresolved_reason"])
        else:
            st.caption("There are no active suggestions to review.")

        rejected = tuple(row for row in universe.candidates if row.disposition == CandidateDisposition.REJECTED)
        if rejected:
            with st.expander(f"Rejected ({len(rejected)})"):
                st.dataframe(_company_table(rejected), hide_index=True)


    if curator_diagnostics_visible(mode):
        st.caption("Curator mode: publication, certification, and evaluation controls remain in Curator Tools.")


def render_current_research_universe_page(*, analyze_company=None) -> None:
    universe = st.session_state.get("current_research_universe")
    if universe is None:
        st.title("Research Universe")
        st.info("Start at Research Launchpad to build a Research Universe.")
        return

    service = ResearchUniverseReviewService()

    def save_current(universe: ResearchUniverse) -> None:
        research_universe_repository_from_env().save(universe)
        st.session_state.current_research_universe = universe

    def set_disposition(key: str, disposition: str) -> None:
        st.session_state.pop("active_universe_analysis_preflight", None)
        current = st.session_state.current_research_universe
        if disposition == CandidateDisposition.INCLUDED.value:
            revised = promote_suggested_candidate(
                current, key, configured_research_universe_input_service(),
            )
            save_current(revised)
            promoted = next((row for row in revised.candidates if row.normalized_matching_key == key), None)
            ResearchUniverseDiagnosticStore().append(
                "suggestion_promoted",
                request_run_id=str(current.provenance.get("request_run_id") or "unavailable"),
                universe_id=current.universe_id,
                universe_version=current.version,
                payload={
                    "matching_key": key,
                    "company_name": promoted.company_name if promoted else None,
                    "ticker": promoted.ticker_or_identifier if promoted else None,
                    "identity_resolution": promoted.identity_status.value if promoted else "candidate missing",
                    "disposition": promoted.disposition.value if promoted else disposition,
                },
            )
            return
        save_current(service.revise(current, dispositions={key: disposition}))

    def rename_universe(title: str) -> None:
        current = st.session_state.current_research_universe
        if title != current.title:
            save_current(replace(
                current, title=title, updated_at=datetime.now(timezone.utc),
            ))

    def add_manual(raw: str) -> None:
        known_records = tuple(
            record for candidate in st.session_state.current_research_universe.candidates
            for record in candidate.source_records
        )
        parsed, records = configured_research_universe_input_service().resolve(
            raw,
            source_reference=f"session:{universe.universe_id}:manual-addition",
            known_records=known_records,
        )
        if parsed.invalid_values:
            st.warning("Ticker symbols are required. Check: " + ", ".join(parsed.invalid_values))
        if records:
            st.session_state.pop("active_universe_analysis_preflight", None)
            save_current(service.revise(
                st.session_state.current_research_universe,
                additional_starting_companies=records,
            ))
            st.session_state.pop(f"current_universe_{universe.universe_id}_v{universe.version}_manual_input", None)
            st.rerun()
        else:
            st.warning("Enter at least one ticker symbol.")

    def analyze_universe() -> None:
        try:
            client = TradierClient()
        except Exception as error:
            client = _UnavailableMarketDataClient(error)
        st.session_state.active_universe_analysis_preflight = preflight_research_universe(
            st.session_state.current_research_universe.downstream_handoff(), client,
        )
        st.rerun()

    def continue_analysis() -> None:
        preflight_state = st.session_state.active_universe_analysis_preflight
        current_handoff = st.session_state.current_research_universe.downstream_handoff()
        current_identity = tuple(
            (row.matching_key, row.ticker_or_identifier, row.identity_status)
            for row in current_handoff.ordered_members
        )
        preflight_identity = tuple(
            (row.matching_key, row.ticker_or_identifier, row.identity_status)
            for row in preflight_state.handoff.ordered_members
        )
        if (
            current_handoff.universe_id != preflight_state.handoff.universe_id
            or current_handoff.universe_version != preflight_state.handoff.universe_version
            or current_identity != preflight_identity
        ):
            st.session_state.pop("active_universe_analysis_preflight", None)
            st.error("Research Universe membership changed. Run Analyze Universe again to validate the current membership.")
            return
        repository, signal_repository = configured_technical_observation_repositories()
        repository.initialize()
        analysis_run = execute_research_universe_analysis(
            preflight_state, client=TradierClient(), repository=repository,
            signal_repository=signal_repository,
        )
        st.session_state.active_universe_analysis_run = analysis_run
        st.session_state.pop("active_universe_analysis_snapshot_id", None)
        st.session_state.pop("active_universe_analysis_snapshot_persistence_error", None)
        try:
            snapshot = persist_completed_universe_analysis_snapshot(
                handoff=preflight_state.handoff,
                run=analysis_run,
                observation_repository=repository,
                snapshot_repository=universe_analysis_snapshot_repository_from_env(),
            )
            st.session_state.active_universe_analysis_snapshot_id = snapshot.snapshot_id
            current = st.session_state.current_research_universe
            save_current(replace(
                current.with_state(UniverseState.ANALYZED),
                analysis_references=tuple(dict.fromkeys(
                    (*current.analysis_references, snapshot.snapshot_id)
                )),
            ))
        except Exception as error:
            # The reconciled current run remains valid and displayable.  Only its
            # durable historical record failed, which must remain explicit.
            st.session_state.active_universe_analysis_snapshot_persistence_error = str(error)
        ResearchUniverseDiagnosticStore().append(
            "analysis_ledger_finalized",
            request_run_id=str(st.session_state.current_research_universe.provenance.get("request_run_id") or analysis_run.scan_id),
            universe_id=analysis_run.universe_id,
            universe_version=analysis_run.universe_version,
            payload={
                "analysis_run_id": analysis_run.scan_id,
                "ledger": analysis_run.ledger,
            },
        )
        st.session_state.active_universe_analysis_handoff = preflight_state.handoff
        for key in (
            "tam_ticker_search", "tam_tickers", "tam_trend_states",
            "tam_momentum_states", "tam_volatility_states", "tam_scan_id",
            "tam_latest_scan_only", "tam_browse_historical_scans",
        ):
            st.session_state.pop(key, None)
        request_navigation("Universe Analysis")

    def open_saved_analysis() -> None:
        handoff = universe.downstream_handoff()
        snapshot = universe_analysis_snapshot_repository_from_env().get_latest_for_universe(
            universe.universe_id, universe.version,
        )
        if snapshot is None or snapshot.membership_digest != build_membership_digest(handoff):
            st.error("There is no saved analysis for this exact membership.")
            return
        ledger = tuple(
            AnalysisLedgerEntry(
                member.matching_key, member.company_name, member.ticker_or_identifier,
                IdentityStatus(member.identity_status), AnalysisMemberStatus(member.analysis_status),
                member.analysis_status_reason,
            )
            for member in snapshot.members
        )
        analyzed = tuple(entry.ticker_or_identifier for entry in ledger if entry.status == AnalysisMemberStatus.ANALYZED)
        unavailable = tuple(
            entry.ticker_or_identifier for entry in ledger
            if entry.status != AnalysisMemberStatus.ANALYZED and entry.ticker_or_identifier
        )
        st.session_state.active_universe_analysis_handoff = handoff
        st.session_state.active_universe_analysis_run = ResearchUniverseAnalysisRun(
            universe_id=snapshot.universe_id,
            universe_version=snapshot.universe_version,
            universe_title=snapshot.universe_title,
            research_question=snapshot.research_question,
            requested_constituent_count=snapshot.total_universe_member_count,
            requested_tickers=handoff.approved_constituents,
            analyzed_tickers=analyzed,
            unavailable_tickers=unavailable,
            timestamp=snapshot.completed_at,
            scan_id=snapshot.analysis_run_id,
            ledger=ledger,
        )
        st.session_state.active_universe_analysis_snapshot_id = snapshot.snapshot_id
        st.session_state.pop("active_universe_analysis_snapshot_persistence_error", None)
        st.session_state.pop("active_universe_analysis_demo_rows", None)
        request_navigation("Universe Analysis")

    render_research_universe_review(
        universe,
        on_disposition=set_disposition,
        on_add_manual=add_manual,
        on_analyze_universe=analyze_universe,
        preflight=st.session_state.get("active_universe_analysis_preflight"),
        on_continue_analysis=continue_analysis,
        on_rename=rename_universe,
        on_open_saved_analysis=open_saved_analysis if universe.analysis_references else None,
        analyze_company=analyze_company,
        key_prefix=f"current_universe_{universe.universe_id}_v{universe.version}",
    )
