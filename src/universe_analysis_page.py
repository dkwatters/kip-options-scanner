"""User-facing renderer for one exact Research Universe analysis run."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd
import streamlit as st

from src.navigation import request_navigation
from src.developer_test_data_streamlit import render_developer_test_data_controls
from src.research_repository import research_repository_from_env
from src.universe_analysis_presentation_service import (
    PresentationAssemblyStatus,
    build_universe_analysis_presentation,
)
from src.universe_analysis_snapshot_repository import (
    universe_analysis_snapshot_repository_from_env,
)
from src.universe_analysis_streamlit_adapter import (
    build_consolidated_company_comparison_rows,
    build_universe_analysis_streamlit_view_model,
    filter_consolidated_company_rows,
)
from src.universe_analysis import (
    PRESENTATION_EXTENSION_THRESHOLDS,
    analysis_explanation,
    analysis_summary,
    filter_analysis_rows,
    ranked_analysis_rows,
)
from src.signal_status_ui import render_signal_persistence_failure


def _count_rows(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for row in rows:
        label = str(row.get(field) or "Unavailable")
        counts[label] = counts.get(label, 0) + 1
    return [{"State": label, "Count": count} for label, count in sorted(counts.items())]


def _percent(value: Any) -> str:
    try:
        return f"{float(value):+.1%}"
    except (TypeError, ValueError):
        return "Unavailable"


def _decimal(value: Any, *, prefix: str = "", places: int = 2) -> str:
    try:
        return f"{prefix}{float(value):,.{places}f}"
    except (TypeError, ValueError):
        return "Unavailable"


def _moving_average_interpretation(value: Any, period: int) -> str:
    try:
        distance = float(value)
    except (TypeError, ValueError):
        return "Relationship unavailable"
    horizon = {20: "short-term", 50: "intermediate", 200: "long-term"}[period]
    elevated = {20: 0.08, 50: 0.15, 200: 0.30}[period]
    moderate = {20: 0.04, 50: 0.08, 200: 0.15}[period]
    if distance < 0:
        return f"Below {horizon} trend"
    if distance >= elevated:
        return f"Above {horizon} trend; elevated extension caution"
    if distance >= moderate:
        return f"Above {horizon} trend; moderately extended"
    return f"Near or above {horizon} trend"


def core_factor_rows(row: dict[str, Any]) -> list[dict[str, str]]:
    """Investor-facing formatting only; stored observations remain untouched."""
    sma_labels = {20: "20-day SMA", 50: "50-day SMA", 200: "200-day SMA"}
    states = {
        "trend": row.get("trend_label") or "Unavailable",
        "momentum": row.get("momentum_label") or "Unavailable",
        "extension": row.get("extension_label") or "Unavailable",
        "volatility": row.get("volatility_label") or "Unavailable",
    }
    macd = str(row.get("macd_state") or "unavailable").casefold()
    rsi_regime = str(row.get("rsi_regime") or "unavailable").replace("_", " ")
    rows = [{
        "Group": "Trend & Position", "Factor": "Price",
        "Value": _decimal(row.get("price"), prefix="$"), "Interpretation": "Current observed price",
    }]
    for period in (20, 50, 200):
        distance = row.get(f"price_vs_sma_{period}")
        rows.extend(({
            "Group": "Trend & Position", "Factor": f"Price vs. {sma_labels[period]}",
            "Value": _percent(distance),
            "Interpretation": _moving_average_interpretation(distance, period),
        }, {
            "Group": "Trend & Position", "Factor": sma_labels[period],
            "Value": _decimal(row.get(f"sma_{period}"), prefix="$"),
            "Interpretation": "Moving-average level",
        }))
    rows.extend((
        {"Group": "Trend & Position", "Factor": "Trend", "Value": str(states["trend"]), "Interpretation": str(states["trend"])},
        {"Group": "Momentum", "Factor": "RSI", "Value": _decimal(row.get("rsi_14")), "Interpretation": f"{rsi_regime.capitalize()} RSI"},
        {"Group": "Momentum", "Factor": "MACD histogram", "Value": _decimal(row.get("macd_histogram")), "Interpretation": f"{macd.capitalize()} MACD"},
        {"Group": "Momentum", "Factor": "Momentum", "Value": str(states["momentum"]), "Interpretation": f"{states['momentum']} momentum"},
        {"Group": "Risk / Positioning", "Factor": "Extension", "Value": str(states["extension"]), "Interpretation": f"{states['extension']} — consider entry positioning"},
        {"Group": "Risk / Positioning", "Factor": "Volatility", "Value": str(states["volatility"]), "Interpretation": f"{states['volatility']} price variability"},
        {"Group": "Technical Data", "Factor": "Technical Profile Score", "Value": _decimal(row.get("technical_profile_score"), places=1), "Interpretation": "Experimental descriptive score"},
    ))
    return rows


def _semantic_color(value: Any) -> str:
    label = str(value or "").casefold()
    if "elevated" in label or "mixed" in label or "neutral" in label:
        return "color: #9a6700"
    if any(token in label for token in ("bullish", "positive", "constructive")):
        return "color: #137333"
    if any(token in label for token in ("bearish", "negative", "deteriorating", "below")):
        return "color: #b3261e"
    return ""


def _reset_filters() -> None:
    for key in ("tam_ticker_search", "tam_profile_choice", "tam_profiles", "tam_trend_states", "tam_momentum_states",
                "tam_volatility_states", "tam_intelligence", "tam_changed", "tam_membership", "tam_distribution_category", "tam_distribution_view"):
        st.session_state.pop(key, None)
    for view in ("Profile", "Trend", "Momentum", "Volatility"):
        st.session_state.pop(f"tam_distribution_category_{view}", None)


@dataclass(frozen=True)
class _PresentationContext:
    view: Any = None
    first_observation: bool = False
    current_read: str = "Comparison context is unavailable for this observation."
    comparison_summary: str = "Comparison unavailable"
    caveats: tuple[str, ...] = ()
    snapshot_lines: tuple[str, ...] = ()


def _load_presentation_intelligence(snapshot_id: str) -> _PresentationContext:
    """Load deterministic presentation facts without deciding page placement."""
    try:
        bundle = build_universe_analysis_presentation(
            snapshot_id, universe_analysis_snapshot_repository_from_env(),
        )
    except Exception as error:
        st.warning("The completed analysis is available, but its intelligence presentation could not be assembled. " + str(error))
        return _PresentationContext()
    if bundle.status == PresentationAssemblyStatus.CURRENT_SNAPSHOT_UNAVAILABLE:
        st.warning("The completed analysis is available, but its persisted snapshot could not be loaded.")
        return _PresentationContext()
    if bundle.status == PresentationAssemblyStatus.FIRST_SNAPSHOT:
        return _PresentationContext(
            first_observation=True,
            current_read=(
                "This is the first persisted observation. Current rankings are available; "
                "interval changes require a prior snapshot."
            ),
            comparison_summary="First observation · no baseline for interval changes",
            snapshot_lines=(
                f"Current snapshot: {bundle.current_snapshot.snapshot_id}",
                f"Analysis run: {bundle.current_snapshot.analysis_run_id}",
                "Comparison status: no prior snapshot",
            ),
        )

    view = build_universe_analysis_streamlit_view_model(bundle)
    current_read = view.section("current_read")
    caveats = view.section("caveats")
    return _PresentationContext(
        view=view,
        current_read=(
            current_read.rows[0].value if current_read.rows
            else "No deterministic current-read narrative is available."
        ),
        comparison_summary=(
            f"Comparison: {view.comparison_status.replace('_', ' ')} · "
            f"Material changes: {view.material_change_count} · "
            f"Attention candidates: {view.attention_candidate_count} · "
            f"Membership changes: {view.membership_change_count}"
        ),
        caveats=tuple(row.value for row in caveats.rows),
        snapshot_lines=(
            f"Universe: {view.universe_id} · version {view.universe_version}",
            f"Current observation: {view.current_observation_at or 'Unavailable'}",
            f"Baseline observation: {view.baseline_observation_at or 'Unavailable'}",
            f"Comparison: {view.comparison_status.replace('_', ' ')}",
            f"Current snapshot: {view.current_snapshot_id}",
            f"Baseline snapshot: {view.baseline_snapshot_id or 'Unavailable'}",
            f"Analysis run: {view.analysis_run_id}",
            f"Unavailable members: {view.unavailable_count}",
        ),
    )


def render_universe_analysis() -> None:
    render_developer_test_data_controls()
    handoff = st.session_state.get("active_universe_analysis_handoff")
    run = st.session_state.get("active_universe_analysis_run")
    with st.container(horizontal=True, gap="small", vertical_alignment="center"):
        if st.button("Back to Research Universe", icon=":material/arrow_back:", type="tertiary"):
            request_navigation("Research Universe")
        if run is not None:
            st.caption("Universe Analysis")
    if handoff is None or run is None:
        st.title("Universe Analysis")
        st.error(
            "No exact Research Universe analysis run is selected. Return to the Research "
            "Universe and choose Analyze Universe; historical scans are not substituted."
        )
        return
    if run.universe_id != handoff.universe_id or run.universe_version != handoff.universe_version:
        st.title("Universe Analysis")
        st.error("The selected run does not match the active Research Universe version.")
        return

    unavailable = tuple(entry for entry in run.ledger if entry.status.value != "analyzed")
    if len(run.ledger) != run.requested_constituent_count or len(run.analyzed_tickers) + len(unavailable) != run.requested_constituent_count:
        st.title("Universe Analysis")
        st.error("The analysis ledger does not reconcile to exact Research Universe membership.")
        return

    st.title(run.universe_title)
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.caption(
            f"{run.requested_constituent_count} universe members / {len(run.analyzed_tickers)} analyzed"
        )
        if unavailable:
            attention = st.popover(f"Needs attention ({len(unavailable)} unavailable)")
        else:
            st.caption("0 unavailable")
    if unavailable:
        with attention:
            st.dataframe(pd.DataFrame([{
                "Company": entry.company_name,
                "Ticker or identifier": entry.ticker_or_identifier or "Unresolved",
                "Status": entry.status.value, "Reason": entry.reason,
            } for entry in unavailable]), hide_index=True)
            st.caption("These members remain part of the Research Universe and are not ranked.")
    persistence_error = st.session_state.get(
        "active_universe_analysis_snapshot_persistence_error"
    )
    if persistence_error:
        st.warning(
            "This analysis completed, but its historical snapshot could not be saved. "
            "The current analysis remains available. Details: " + persistence_error
        )
    signal_persistence_error = getattr(run, "signal_persistence_error", None)
    if signal_persistence_error:
        render_signal_persistence_failure(signal_persistence_error)
    observation_event_error = getattr(run, "observation_event_persistence_error", None)
    if observation_event_error:
        st.warning(
            "Signals were saved, but Observation Events could not be recorded. "
            "Historical Signals remain unchanged. Details: " + observation_event_error
        )
    selection_scope = f"{run.universe_id}:v{run.universe_version}:{run.scan_id}"
    active_key = "universe_analysis_active_company"
    active = st.session_state.get(active_key)
    if not isinstance(active, dict) or active.get("scope") != selection_scope:
        active = None
        st.session_state.pop(active_key, None)
    demo_rows = st.session_state.get("active_universe_analysis_demo_rows")
    is_demo = str(run.universe_id).startswith("demo-")
    try:
        repository = research_repository_from_env()
        observations = (
            {"rows": tuple(demo_rows), "available_scan_ids": ()}
            if is_demo and demo_rows is not None else
            repository.technical_analysis_observations(
                tickers=list(run.analyzed_tickers), latest_scan_only=False, scan_id=run.scan_id,
            )
        )
    except Exception as error:
        st.error("The exact Research Universe analysis could not be loaded: " + str(error))
        return
    raw_rows = list(observations["rows"])
    observed = [str(row.get("ticker") or "").upper() for row in raw_rows]
    if len(raw_rows) != len(run.analyzed_tickers) or set(observed) != set(run.analyzed_tickers):
        st.error(
            "Exact-universe execution is incomplete: stored observations do not reconcile to "
            "the analyzed-member ledger. Historical observations will not be substituted."
        )
        return

    names = {
        str(entry.ticker_or_identifier or "").upper(): entry.company_name
        for entry in run.ledger if entry.ticker_or_identifier
    }
    ranked = ranked_analysis_rows(raw_rows, names)
    try:
        summary = analysis_summary(ranked)
    except ValueError as error:
        st.error(str(error))
        return
    snapshot_id = st.session_state.get("active_universe_analysis_snapshot_id")
    presentation = _PresentationContext()
    if snapshot_id:
        presentation = _load_presentation_intelligence(snapshot_id)
    elif not persistence_error:
        st.warning("The completed analysis is available, but no persisted snapshot is selected for intelligence presentation.")
    profiles = summary["profiles"]
    consolidated = build_consolidated_company_comparison_rows(
        ranked, presentation.view, first_observation=presentation.first_observation,
    )
    trend_options = sorted({str(row["trend_label"]) for row in ranked if row.get("trend_label")})
    momentum_options = sorted({str(row["momentum_label"]) for row in ranked if row.get("momentum_label")})
    volatility_options = sorted({str(row["volatility_label"]) for row in ranked if row.get("volatility_label")})
    intelligence_options = [
        label for label in ("Leader", "Laggard", "Attention")
        if any(label in row.intelligence for row in consolidated)
    ]
    membership_options = [
        label for label in ("Existing", "Added", "Removed")
        if any(row.membership == label for row in consolidated)
    ]
    has_changes = any(row.change_type is not None for row in consolidated)

    top_left, top_right = st.columns(2)
    with top_left.container(border=True, height="stretch", gap="small"):
        st.markdown("**Original research question**")
        st.write(run.research_question or "No research question was recorded.")
    with top_right.container(border=True, height="stretch", gap="small"):
        st.markdown("**Current read**")
        st.write(presentation.current_read)
        st.caption(presentation.comparison_summary)

    bottom_left, bottom_right = st.columns(2)
    with bottom_left.container(border=True, height="stretch", gap="small"):
        st.markdown("**Universe profile**")
        profile_choices = ["All"] + [
            label for label in ("Strong", "Constructive", "Mixed", "Weak")
            if profiles[label] > 0
        ]
        selected_profile = st.segmented_control(
            "Technical profile",
            profile_choices,
            default="All",
            format_func=lambda label: f"{label} · {len(ranked) if label == 'All' else profiles[label]}",
            key="tam_profile_choice",
            label_visibility="collapsed",
        ) or "All"
    with bottom_right.container(border=True, height="stretch", gap="small"):
        caveats_column, filters_column = st.columns([4, 1], vertical_alignment="center")
        caveats_column.markdown("**Caveats and filters**")
        if presentation.caveats:
            for caveat in presentation.caveats:
                caveats_column.caption(f":material/warning: {caveat}")
        else:
            caveats_column.caption("No comparison caveats were emitted.")
        with filters_column.popover("Filters", icon=":material/tune:"):
            trend_filter = st.multiselect("Trend", trend_options, key="tam_trend_states")
            momentum_filter = st.multiselect("Momentum", momentum_options, key="tam_momentum_states")
            volatility_filter = st.multiselect("Volatility", volatility_options, key="tam_volatility_states")
            intelligence_filter = (
                st.multiselect("Intelligence", intelligence_options, key="tam_intelligence")
                if intelligence_options else []
            )
            membership_filter = (
                st.multiselect("Membership", membership_options, key="tam_membership")
                if membership_options else []
            )
            changed_filter = st.toggle("Materially changed", key="tam_changed") if has_changes else False
            st.button("Reset filters", icon=":material/restart_alt:", on_click=_reset_filters)
            show_details = st.toggle("Show all comparison columns", key="tam_full_comparison")

    comparison_column, distribution_column = st.columns([5, 3], gap="medium")
    with distribution_column:
        st.subheader("Universe distribution")
        with st.container(border=True, gap="small", key="tam-distribution"):
            st.caption(f"Share of all {len(ranked)} analyzed companies")
            distribution_view = st.selectbox(
                "View", ("Profile", "Trend", "Momentum", "Volatility"),
                key="tam_distribution_view", label_visibility="collapsed",
            )
            distribution_field = {
                "Profile": "technical_profile", "Trend": "trend_label",
                "Momentum": "momentum_label", "Volatility": "volatility_label",
            }[distribution_view]
            distribution_rows = (
                [{"State": label, "Count": profiles[label]} for label in ("Strong", "Constructive", "Mixed", "Weak")]
                if distribution_view == "Profile" else _count_rows(ranked, distribution_field)
            )
            for row in distribution_rows:
                label, bar, amount = st.columns([2.2, 2.8, 1.45], gap="small", vertical_alignment="center")
                share = row["Count"] / len(ranked) if ranked else 0
                label.caption(row["State"])
                bar.progress(share)
                amount.caption(f"{row['Count']} / {share:.0%}")
            category_key = f"tam_distribution_category_{distribution_view}"
            category = st.selectbox(
                "Filter by category", ["All"] + [row["State"] for row in distribution_rows],
                key=category_key,
            )
            if category != "All":
                st.caption(f"Active filter: {distribution_view} / {category}")
                st.button("Clear category filter", on_click=st.session_state.update, kwargs={category_key: "All"})
    with comparison_column:
        st.subheader("Company comparison")
        search = st.text_input(
            "Filter companies or tickers", key="tam_ticker_search",
            placeholder="Search companies or tickers", label_visibility="collapsed",
        )
        profile_filter = [] if selected_profile == "All" else [selected_profile]
        visible = filter_analysis_rows(
            ranked, search=search, profiles=profile_filter, trends=trend_filter,
            momentum=momentum_filter, volatility=volatility_filter,
        )
        if category != "All":
            visible = [row for row in visible if str(row.get(distribution_field) or "Unavailable") == category]
        current_tickers = {row["ticker"] for row in visible}
        visible_comparison = tuple(row for row in filter_consolidated_company_rows(
            consolidated, intelligence=tuple(intelligence_filter), changed=changed_filter,
            memberships=tuple(membership_filter), profiles=tuple(profile_filter),
        ) if (row.source_row is None and category == "All") or row.ticker in current_tickers)
        st.caption(f"Showing {len(visible_comparison)} of {len(consolidated)} comparison rows")
        comparison = pd.DataFrame([{
            "Rank": row.rank, "Company": row.company, "Ticker": row.ticker,
            "Technical Profile": row.technical_profile, "Trend": row.trend, "Momentum": row.momentum,
            "Positioning": row.positioning, "Volatility": row.volatility,
            "Intelligence": " · ".join(row.intelligence) or "—",
            "Change": row.change_status + (f" · {row.change_summary}" if row.change_summary else ""),
            "Membership": row.membership,
            "Status": row.analysis_status + (f" · {row.comparison_limitation}" if row.comparison_limitation else ""),
            "References": len(row.evidence_refs),
        } for row in visible_comparison])
        styled_comparison = comparison.style.map(
            _semantic_color,
            subset=["Technical Profile", "Trend", "Momentum", "Positioning", "Change"],
        ) if not comparison.empty else comparison
        compact_columns = ["Rank", "Company", "Ticker", "Technical Profile", "Trend", "Volatility"]
        event = st.dataframe(
            styled_comparison,
            hide_index=True,
            height=min(320, 36 + 35 * max(1, len(comparison))),
            column_order=None if show_details or comparison.empty else compact_columns,
            on_select="rerun",
            selection_mode="single-row",
            key=f"universe_company_comparison_{selection_scope}_{tuple(row.ticker for row in visible_comparison)}",
        )
    selected_rows = tuple(event.selection.rows)
    if selected_rows:
        selected_index = selected_rows[-1]
        if 0 <= selected_index < len(visible_comparison):
            selected_comparison = visible_comparison[selected_index]
            if selected_comparison.source_row is not None:
                active = {"scope": selection_scope, "ticker": selected_comparison.ticker}
                st.session_state[active_key] = active
            else:
                st.session_state.pop(active_key, None)
                active = None
    else:
        st.session_state.pop(active_key, None)
        active = None
    visible_tickers = {row.ticker for row in visible_comparison if row.source_row is not None}
    if active and active.get("ticker") not in visible_tickers:
        st.session_state.pop(active_key, None)
        active = None

    if active:
        selected = active["ticker"]
        row = next(item for item in visible if item["ticker"] == selected)
        explanation = analysis_explanation(row)
        with st.container(border=True, gap="small", key="selected-company-detail"):
            identity, profile, action = st.columns([3, 2, 2], gap="small", vertical_alignment="center")
            with identity:
                st.subheader(f"{row['company_name']} ({selected})", anchor=False)
                st.write(f"Rank #{row['rank']} of {len(ranked)} analyzed")
            profile.metric("Current Technical Profile", row["technical_profile"])
            open_company = action.button("View Company Analysis", key="view_company_analysis")
            st.write(explanation["summary"])

            support, risks = st.columns(2)
            with support.container(border=True, height="stretch", gap="small"):
                st.markdown("#### :green[:material/check_circle:] Why it ranks here")
                positives = explanation["positives"]
                if positives:
                    for item in positives:
                        st.markdown(f":green[:material/check:] {item}")
                else:
                    st.caption("The available indicators do not fully support a positive factor.")

            with risks.container(border=True, height="stretch", gap="small"):
                st.markdown("#### :orange[:material/warning:] Watch-outs")
                watchouts = explanation["watchouts"]
                if watchouts:
                    for item in watchouts:
                        st.markdown(f":orange[:material/priority_high:] {item}")
                else:
                    st.caption("The current indicators show no significant extension or momentum concerns.")

            with st.container(key="company-core-factors", gap=None), st.expander(
                "Core Factors", icon=":material/table_chart:", expanded=True,
            ):
                st.html("""
                    <style>
                    .st-key-selected-company-detail h4,
                    .st-key-company-core-factors summary p {
                        font-size: 1.25rem;
                        font-weight: 600;
                    }
                    </style>
                """)
                factor_frame = pd.DataFrame(core_factor_rows(row))
                st.dataframe(
                    factor_frame.style.map(_semantic_color, subset=["Interpretation"]),
                    hide_index=True,
                    height=280,
                )
            st.caption(f"Observation timestamp: {row.get('technical_timestamp') or 'Unavailable'}")
            if open_company:
                st.session_state.company_analysis_context = {
                    "ticker": selected, "company_name": row["company_name"], "row": row,
                    "parent_handoff": handoff, "parent_universe_id": run.universe_id,
                    "parent_universe_version": run.universe_version,
                    "parent_universe_title": run.universe_title,
                    "analysis_run_reference": run.scan_id,
                    "observation_timestamp": row.get("technical_timestamp"),
                    "return_destination": "Universe Analysis",
                }
                request_navigation("Company Analysis")

    with st.expander("Snapshot / Comparison Context", icon=":material/history:"):
        if presentation.snapshot_lines:
            for line in presentation.snapshot_lines:
                st.caption(line)
        else:
            st.caption("No persisted comparison context is available.")

    with st.expander("Technical Data & Diagnostics", icon=":material/database:"):
        st.caption(f"Current exact run/scan ID: {run.scan_id}")
        snapshot_id = st.session_state.get("active_universe_analysis_snapshot_id")
        if snapshot_id:
            st.caption(f"Persisted Universe Analysis snapshot ID: {snapshot_id}")
        st.caption(
            "Extension thresholds are experimental presentation-only labels and do not change TAM scores: "
            + str(PRESENTATION_EXTENSION_THRESHOLDS)
        )
        st.dataframe(pd.DataFrame(raw_rows), hide_index=True)
        history = ({"available_scan_ids": ()} if is_demo else
                   repository.technical_analysis_observations(latest_scan_only=False))
        historical_ids = [item for item in history["available_scan_ids"] if item != run.scan_id]
        if historical_ids:
            st.markdown("**Historical scans (compatibility only)**")
            historical_id = st.selectbox("Historical scan ID", [""] + historical_ids, key="tam_scan_id")
            if historical_id:
                historical = repository.technical_analysis_observations(latest_scan_only=False, scan_id=historical_id)
                st.caption("Historical data below does not redefine the current Research Universe analysis.")
                st.dataframe(pd.DataFrame(historical["rows"]), hide_index=True)
