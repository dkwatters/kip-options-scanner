"""Research Launchpad inputs and session-only Research Universe creation."""
from __future__ import annotations

from pathlib import Path
import re
from uuid import uuid4

import streamlit as st

from src.navigation import request_navigation
from src.candidate_identity_validation import (
    CandidateIdentityValidatorV01,
    MarketDataSecurityEvidenceLookup,
)
from src.rce_benchmark_explorer_service import RCEBenchmarkExplorerService
from src.research_conversation import (
    create_research_conversation_provider,
)
from src.research_universe import (
    ResearchUniverseReviewService,
    UniverseSource,
    UniverseType,
    source_record,
)
from src.research_universe_repository import research_universe_repository_from_env
from src.research_universe_library import render_saved_research_universes
from src.research_universe_input import (
    ResearchUniverseInputService,
    configured_research_universe_input_service,
    parse_ticker_input,
)
from src.research_universe_diagnostics import ResearchUniverseDiagnosticStore, raw_provider_artifact
from src.research_universe_discovery_context import (
    build_research_universe_discovery_context_v01,
)


def readable_universe_title(topic_name: str | None, saved_title: str | None, question: str) -> str:
    """Derive a deterministic user-facing title without another model call."""
    base = (topic_name or saved_title or question or "").strip()
    if not base:
        return "Untitled Research Universe"
    concise = re.sub(r"\s+", " ", base).strip(" \t\r\n?.!")
    about_match = re.search(r"\b(?:about|around|covering)\s+(.+)$", concise, flags=re.IGNORECASE)
    if about_match and re.match(
        r"^(?:i(?:'d| would)? like|i want|tell me|help me|what|which|who|can you)",
        concise,
        flags=re.IGNORECASE,
    ):
        concise = about_match.group(1)
    concise = re.sub(
        r"^(?:please\s+)?(?:research|analyze|explore|identify|find|show me)\s+",
        "",
        concise,
        flags=re.IGNORECASE,
    )
    concise = re.sub(r"^(?:the\s+)?companies\s+(?:in|across|within)\s+", "", concise, flags=re.IGNORECASE)
    concise = re.split(r"[,;:]|\s+(?:that|which|who)\b", concise, maxsplit=1, flags=re.IGNORECASE)[0]
    concise = re.sub(r"\s+(?:research\s+)?universe(?:\s+research\s+universe)*\s*$", "", concise, flags=re.IGNORECASE)
    concise = re.sub(r"\s+market\s*$", "", concise, flags=re.IGNORECASE)
    if not concise.strip():
        concise = base
    words = concise.split()
    if len(words) > 7:
        concise = " ".join(words[:7])
    concise = concise.strip(" \t\r\n?.!")
    if concise:
        concise = concise[0].upper() + concise[1:]
    return concise or "Untitled Research Universe"
from src.research_universe_enrichment import (
    ResearchUniverseEnrichmentRequestV01,
    ResearchUniverseEnrichmentService,
)
from src.universe import UniverseError, load_universe


LAUNCHPAD_WIDGET_KEYS = (
    "universe_builder_question",
    "universe_builder_anchors",
    "universe_builder_topic",
    "universe_builder_saved",
    "universe_builder_title",
)


def launch_uses_provider_backed_discovery(established_topic_id: str | None) -> bool:
    """All Launchpad combinations enter context-aware provider enrichment."""
    return True


def suggestions_with_topic_fallback(enriched, stored):
    """Use stored topic candidates only when enrichment returns no eligible suggestions."""
    enriched = tuple(enriched)
    return (enriched, False) if enriched else (tuple(stored), bool(stored))


def start_new_research() -> None:
    """Reset only launchpad draft widgets; preserve navigation and saved/current work."""
    for key in (*LAUNCHPAD_WIDGET_KEYS, "universe_builder_manual_title"):
        st.session_state.pop(key, None)
    st.session_state.pop("active_universe_analysis_handoff", None)
    st.session_state.pop("active_universe_analysis_preflight", None)
    st.session_state.pop("active_universe_analysis_run", None)
    st.session_state.pop("active_universe_analysis_snapshot_id", None)
    st.session_state.pop("active_universe_analysis_snapshot_persistence_error", None)
    request_navigation("Research Launchpad")


def established_topics(service: RCEBenchmarkExplorerService | None = None):
    """Expose the readable 17-topic catalog without benchmark language in the UI."""
    return (service or RCEBenchmarkExplorerService()).list_domains()


def _manual_records(raw: str, universe_id: str, *, known_records=(), use_market_data: bool = False):
    input_service = (
        configured_research_universe_input_service()
        if use_market_data else ResearchUniverseInputService()
    )
    return input_service.resolve(
        raw,
        source_reference=f"session:{universe_id}:manual",
        known_records=known_records,
    )[1]


def _topic_records(service: RCEBenchmarkExplorerService, topic_id: str):
    rows = service.authored_source_candidates(topic_id)
    return tuple(source_record(
        {
            "company_name": row.company_name,
            "ticker_or_identifier": row.ticker_or_identifier,
            "source_page": row.source_page,
            "source_section": row.source_section,
            "source_document": row.source_document,
            "source_corpus_version": row.source_corpus_version,
        },
        UniverseSource.CURATOR_AUTHORED,
        source_reference=(
            f"established-topic:{topic_id}:{row.source_document}:"
            f"{row.source_corpus_version}"
        ),
    ) for row in rows)


def _stored_suggestions(service: RCEBenchmarkExplorerService, topic_id: str):
    return tuple(source_record(
        {
            "company_name": row.company_name,
            "ticker": row.ticker,
            "rank": row.returned_rank,
            "category": row.returned_category,
            "validation_status": row.validation_status,
            "identity_validation_status": (
                "valid" if row.validation_status == "valid" else "unresolved"
            ),
            "identity_status": "resolved" if row.validation_status == "valid" else "unresolved",
        },
        UniverseSource.RCE_GENERATED,
        source_reference=f"stored-rce:{topic_id}",
    ) for row in service.rce_corpus_candidates(topic_id))


def _known_identity_records(service: RCEBenchmarkExplorerService):
    """Project existing reviewed metadata into a deterministic identity catalog."""
    records = []
    for topic in service.list_domains():
        records.extend(_topic_records(service, topic.benchmark_id))
        records.extend(_stored_suggestions(service, topic.benchmark_id))
    return tuple(record for record in records if record.identity_status.value == "resolved")


def _saved_options(root: Path) -> tuple[Path, ...]:
    return tuple(
        path for path in sorted((root / "data").glob("*.csv"))
        if path.stem.casefold() != "universe_default"
    )


def _saved_records(path: Path | None, universe_id: str):
    if path is None:
        return ()
    try:
        rows = load_universe(str(path))
    except UniverseError:
        return ()
    return tuple(source_record(
        {"company_name": row.symbol, "ticker": row.symbol, "compatibility_csv": str(path)},
        UniverseSource.IMPORTED,
        source_reference=f"compatibility-csv:{path}",
    ) for row in rows)


def _provider_suggestions(discovery_context, *, universe_id: str, diagnostic_store=None):
    enrichment_request = ResearchUniverseEnrichmentRequestV01(discovery_context)
    provider = create_research_conversation_provider()
    try:
        from src.tradier_client import TradierClient
        identity_validator = CandidateIdentityValidatorV01(
            current_security_lookup=MarketDataSecurityEvidenceLookup(TradierClient())
        )
    except Exception:
        identity_validator = CandidateIdentityValidatorV01()
    enrichment = ResearchUniverseEnrichmentService(
        provider, identity_validator=identity_validator,
    ).enrich(enrichment_request)
    response = enrichment.provider_response
    records = tuple(source_record(
        {
            **candidate.to_source_mapping(),
            "rank": index,
            "identity_status": (
                "resolved" if candidate.identity_validation.promotion_eligible else "unresolved"
            ),
        }, UniverseSource.RCE_GENERATED,
        source_reference=f"session:rce-enrichment:{candidate.candidate_identity}",
    ) for index, candidate in enumerate(enrichment.candidates, 1))
    title = response.structured_response.get("suggested_research_universe_name")
    request_run_id = str(uuid4())
    (diagnostic_store or ResearchUniverseDiagnosticStore()).append(
        "rce_response_parsed",
        request_run_id=request_run_id,
        universe_id=universe_id,
        universe_version=1,
        payload={
            "request": {
                **enrichment_request.to_dict(),
                "prompt_version": enrichment_request.provider_request().prompt_version,
            },
            "raw_provider_response": raw_provider_artifact(response.raw_response),
            "parsed_candidates": [
                {"company_name": row.company_name, "ticker": row.ticker_or_identifier}
                for row in records
            ],
            "provider_diagnostics": response.metadata.diagnostics(),
            "suppressed_seed_duplicates": enrichment.suppressed_seed_duplicates,
            "enrichment_warnings": enrichment.warnings,
        },
    )
    return records, title, request_run_id


def render_research_universe_builder(*, root: Path = Path("."), analyze_company=None) -> None:
    st.title("Research Launchpad")
    st.write("Start with a question, a company, or an established topic.")

    service = RCEBenchmarkExplorerService()
    known_identities = _known_identity_records(service)
    topics = established_topics(service)
    topic_by_name = {row.benchmark_name: row for row in topics}

    form_column, summary_column = st.columns([3, 2], gap="medium")
    with form_column.container(border=True, height="stretch"):
        question = st.text_area(
            "What are you interested in researching?",
            key="universe_builder_question",
            height=85,
            placeholder="Describe an industry, technology, market segment, investment theme, or competitive landscape.",
        )
        prior_topic = st.session_state.get("universe_builder_topic")
        prior_tickers = parse_ticker_input(st.session_state.get("universe_builder_anchors", ""))
        suggested_title = readable_universe_title(prior_topic, None, question)
        if suggested_title == "Untitled Research Universe" and prior_tickers.entries:
            suggested_title = ", ".join(row.ticker for row in prior_tickers.entries) + " research"
        st.session_state.universe_builder_title = st.session_state.get(
            "universe_builder_manual_title",
            "" if suggested_title == "Untitled Research Universe" else suggested_title,
        )
        title = st.text_input(
            "Research Universe name",
            key="universe_builder_title",
            placeholder=suggested_title if suggested_title != "Untitled Research Universe" else "Name this research project",
            help="The suggested name updates with your inputs until you edit it.",
            on_change=lambda: st.session_state.update(
                universe_builder_manual_title=st.session_state.universe_builder_title,
            ),
        )
        raw_companies = st.text_input(
            "Ticker symbols",
            key="universe_builder_anchors",
            placeholder="Optional, e.g. CRWD, PANW, ZS",
            help="Enter ticker symbols separated by commas.",
        )
        parsed_input = parse_ticker_input(raw_companies)
        if parsed_input.invalid_values:
            st.warning("Ticker symbols are required. Check: " + ", ".join(parsed_input.invalid_values))

        selected_name = st.selectbox(
            "Established research topic (optional)",
            options=(None, *topic_by_name),
            format_func=lambda value: "Choose a topic" if value is None else value,
            key="universe_builder_topic",
        )

    saved_path = None

    preview_id = "launch-preview"
    selected_topic = topic_by_name.get(selected_name)
    resolved_title = title.strip() or "Untitled Research Universe"
    seeded = _topic_records(service, selected_topic.benchmark_id) if selected_topic else ()
    saved = _saved_records(saved_path, preview_id)
    manual = _manual_records(
        raw_companies, preview_id, known_records=(*seeded, *saved, *known_identities),
    )
    preview_universe = ResearchUniverseReviewService().assemble(
        universe_id=preview_id,
        title=resolved_title,
        research_question=question.strip(),
        starting_companies=(*seeded, *saved, *manual),
    )
    starting = preview_universe.approved_membership

    meaningful = bool(question.strip() or selected_topic or manual or saved)
    title_ready = resolved_title != "Untitled Research Universe"
    sources = []
    if selected_topic:
        sources.append("established topic")
    if manual:
        sources.append("manual entry")
    if saved:
        sources.append("saved research")
    with summary_column.container(border=True, height="stretch"):
        ready = meaningful and title_ready
        st.subheader("Ready to launch" if ready else "Your starting point")
        if ready:
            st.caption("Research Universe name")
            st.markdown("**" + resolved_title + "**")
            if question.strip():
                st.caption("Research question")
                st.write(question.strip())
            if selected_topic:
                st.caption("Established topic")
                st.write(selected_name)
            if starting:
                st.caption(f"Starting companies ({len(starting)})")
                st.write(", ".join(row.ticker_or_identifier or row.company_name for row in starting))
        elif meaningful:
            st.caption("Name this Research Universe to launch.")
        else:
            st.write("Enter a research question, add tickers you know, or choose an established topic. You can combine these starting points.")
        if st.button("Launch Research", type="primary", disabled=not ready, width="stretch"):
            universe_id = str(uuid4())
            base_starting = (
                (_topic_records(service, selected_topic.benchmark_id) if selected_topic else ())
                + _saved_records(saved_path, universe_id)
            )
            unresolved_manual = _manual_records(raw_companies, universe_id, known_records=base_starting)
            provider_error = None
            request_run_id = f"non-live:{universe_id}"
            predefined_identity = (
                f"established-topic:{selected_topic.benchmark_id}" if selected_topic
                else f"compatibility-csv:{saved_path}" if saved_path else None
            )
            discovery_context = build_research_universe_discovery_context_v01(
                research_question=question.strip() or (selected_topic.question if selected_topic else ""),
                predefined_records=base_starting,
                manual_records=unresolved_manual,
                manual_input=(row.ticker for row in parse_ticker_input(raw_companies).entries),
                predefined_universe_identity=predefined_identity,
                predefined_universe_name=selected_name or (saved_path.stem if saved_path else None),
                creation_metadata={"workflow": "research_launchpad", "universe_id": universe_id},
            )
            try:
                suggestions, _generated_title, request_run_id = _provider_suggestions(
                    discovery_context, universe_id=universe_id,
                )
            except Exception as error:
                suggestions = ()
                provider_error = str(error)
            fallback_used = False
            if selected_topic and not suggestions:
                suggestions, fallback_used = suggestions_with_topic_fallback(
                    suggestions, _stored_suggestions(service, selected_topic.benchmark_id),
                )
            manual_records = _manual_records(
                raw_companies, universe_id,
                known_records=(*base_starting, *suggestions, *known_identities),
                use_market_data=True,
            )
            starting_records = (*base_starting, *manual_records)
            universe = ResearchUniverseReviewService().assemble(
                universe_id=universe_id,
                title=resolved_title,
                research_question=question.strip() or (selected_topic.question if selected_topic else ""),
                starting_companies=starting_records,
                rce_suggestions=suggestions,
                established_topic=selected_name,
                provenance={
                    "persistence": "research_universe_repository",
                    "universe_type": UniverseType.SYSTEM_SEEDED if selected_topic else UniverseType.PRIVATE_USER,
                    "established_topic_id": selected_topic.benchmark_id if selected_topic else None,
                    "source_summary": ", ".join(sources) or "Question only",
                    "original_question": question,
                    "original_company_input": raw_companies,
                    "saved_research_source": str(saved_path) if saved_path else None,
                    "provider_error": provider_error,
                    "request_run_id": request_run_id,
                    "discovery_context": discovery_context.to_dict(),
                    "stored_topic_fallback_used": fallback_used,
                    "current_discovery_execution": "context_aware_enrichment",
                },
            )
            research_universe_repository_from_env().save(universe)
            st.session_state.current_research_universe = universe
            st.session_state.pop("active_universe_analysis_preflight", None)
            st.session_state.pop("active_universe_analysis_handoff", None)
            st.session_state.pop("active_universe_analysis_run", None)
            st.session_state.pop("active_universe_analysis_snapshot_id", None)
            st.session_state.pop("active_universe_analysis_snapshot_persistence_error", None)
            request_navigation("Research Universe")

    render_saved_research_universes(
        root=root,
        key_prefix="launchpad_saved",
        empty_message="No saved Research Universes are available yet.",
    )
