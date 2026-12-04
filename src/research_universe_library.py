"""Shared saved Research Universe collection for every product entry point."""
from __future__ import annotations

from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import streamlit as st

from src.navigation import request_navigation
from src.research_universe import (
    ResearchUniverseReviewService,
    UniverseSource,
    UniverseType,
    source_record,
)
from src.research_universe_repository import (
    recover_universe_from_snapshot,
    research_universe_repository_from_env,
)
from src.universe import UniverseError, load_universe


def _legacy_title(path: Path) -> str:
    return path.stem.replace("_", " ").title().removesuffix(" V1")


def _legacy_id(path: Path) -> str:
    return str(uuid5(NAMESPACE_URL, f"kip-options-scanner:{path.resolve()}"))


def _legacy_universe(path: Path, universe_id: str):
    rows = load_universe(str(path))
    records = tuple(
        source_record(
            {"company_name": row.symbol, "ticker": row.symbol, "compatibility_csv": str(path)},
            UniverseSource.IMPORTED,
            source_reference=f"compatibility-csv:{path}",
        )
        for row in rows
    )
    return ResearchUniverseReviewService().assemble(
        universe_id=universe_id,
        title=_legacy_title(path),
        starting_companies=records,
        provenance={
            "persistence": "compatibility_csv",
            "universe_type": UniverseType.IMPORTED,
            "saved_research_source": str(path),
            "source_summary": "Compatibility CSV data",
        },
    )


def saved_research_universe_collection(*, root: Path = Path(".")):
    """Return the complete account-free collection using one retrieval path."""
    repository = research_universe_repository_from_env()
    persisted = repository.list_all()
    persisted_ids = {item.universe_id for item in persisted}
    orphaned = repository.list_orphaned_snapshots()
    legacy = []
    for path in sorted((root / "data").glob("*.csv")):
        if path.stem.casefold() == "universe_default":
            continue
        universe_id = _legacy_id(path)
        if universe_id in persisted_ids:
            continue
        try:
            member_count = len(load_universe(str(path)))
        except UniverseError:
            member_count = None
        legacy.append((path, universe_id, member_count))
    return repository, persisted, orphaned, tuple(legacy)


def render_saved_research_universes(
    *,
    root: Path = Path("."),
    key_prefix: str,
    empty_message: str = "Saved Research Universes will appear here.",
) -> None:
    """Render saved projects with actions keyed by identity."""
    repository, persisted, orphaned, legacy = saved_research_universe_collection(root=root)

    def open_universe(universe_id, *, snapshot=None, path=None):
        if snapshot is not None:
            universe = recover_universe_from_snapshot(snapshot)
            repository.save(universe)
        elif path is not None:
            universe = _legacy_universe(path, universe_id)
            repository.save(universe)
        else:
            universe = repository.get(universe_id)
        st.session_state.current_research_universe = universe
        request_navigation("Research Universe")

    rows = [
        (item.title, len(item.approved_membership), item.state.value.replace("_", " ").capitalize(),
         item.universe_id, {})
        for item in persisted
    ] + [
        (item.title, item.member_count, "Recoverable analysis", item.universe_id, {"snapshot": item.snapshot})
        for item in orphaned
    ] + [
        (_legacy_title(path), count, "Imported", universe_id, {"path": path})
        for path, universe_id, count in legacy
    ]
    with st.container(border=True, gap=None, key=f"saved-table-{key_prefix}"):
        st.subheader("Continue research")
        if not rows:
            st.caption(empty_message)
            return
        st.html("""
            <style>
            [class*="st-key-saved-table-"] [data-testid="stHorizontalBlock"] {padding: .25rem .65rem; border-bottom: 1px solid #e1e8ef; flex-wrap: nowrap !important;}
            [class*="st-key-saved-table-"] [class*="_saved_headers"] [data-testid="stHorizontalBlock"] {background: #eaf1f7;}
            [class*="st-key-saved-table-"] [data-testid="stColumn"] {min-width: 0 !important;}
            [class*="st-key-saved-table-"] button {min-height: 2rem; color: #124d70;}
            @media (max-width: 600px) {
                [class*="st-key-saved-table-"] [data-testid="stHorizontalBlock"] {gap: .4rem; padding-inline: 0;}
                [class*="st-key-saved-table-"] p {font-size: .8rem; overflow-wrap: anywhere;}
            }
            </style>
        """)
        widths = [4, 1.35, 1.8, 1]
        with st.container(key=f"{key_prefix}_saved_headers"):
            for column, label in zip(st.columns(widths, gap="small"), ("Research universe", "Companies", "Status", "Open")):
                column.markdown(f"**{label}**")
        for title, count, status, universe_id, origin in rows:
            name, companies, state, action = st.columns(widths, gap="small", vertical_alignment="center")
            name.write(title)
            companies.write(str(count) if count is not None else "Unavailable")
            state.write(status)
            if action.button("Open", key=f"{key_prefix}_{universe_id}", disabled=count is None, help=f"Open {title}"):
                open_universe(universe_id, **origin)
