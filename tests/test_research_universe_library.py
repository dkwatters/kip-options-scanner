from streamlit.testing.v1 import AppTest

from dataclasses import replace
from pathlib import Path

from src.research_universe import ResearchUniverseReviewService
from src.research_universe_library import saved_research_universe_collection
from src.research_universe_repository import SQLiteResearchUniverseRepository


def test_shared_collection_returns_all_persisted_universes_in_repository_order(
    tmp_path: Path, monkeypatch,
):
    repository = SQLiteResearchUniverseRepository(tmp_path / "research.sqlite3")
    first = ResearchUniverseReviewService().assemble(
        universe_id="first", title="First project", research_question="First question",
    )
    second = ResearchUniverseReviewService().assemble(
        universe_id="second", title="Second project", research_question="Second question",
    )
    repository.save(first)
    repository.save(replace(second, updated_at=first.updated_at))
    monkeypatch.setattr(
        "src.research_universe_library.research_universe_repository_from_env",
        lambda: repository,
    )

    _, persisted, orphaned, legacy = saved_research_universe_collection(root=tmp_path)

    assert {item.universe_id for item in persisted} == {"first", "second"}
    assert orphaned == ()
    assert legacy == ()


def test_user_title_round_trips_as_canonical_display_name(tmp_path: Path):
    repository = SQLiteResearchUniverseRepository(tmp_path / "research.sqlite3")
    universe = ResearchUniverseReviewService().assemble(
        universe_id="named", title="Initial suggestion", research_question="Separate metadata?",
    )

    repository.save(replace(universe, title="Analyst-controlled title"))

    loaded = repository.get("named")
    assert loaded is not None
    assert loaded.title == "Analyst-controlled title"
    assert loaded.research_question == "Separate metadata?"


def test_projects_with_the_same_title_open_individually(tmp_path, monkeypatch):
    path = tmp_path / "research.sqlite"
    monkeypatch.setenv("RESEARCH_SQLITE_PATH", str(path))
    repository = SQLiteResearchUniverseRepository(path)
    for identity in ("first", "second"):
        repository.save(ResearchUniverseReviewService().assemble(
            universe_id=identity, title="Same title", research_question=identity,
        ))
    source = """
import streamlit as st
from src.research_universe_library import render_saved_research_universes
if not st.session_state.get("pending_selected_page"):
    render_saved_research_universes(key_prefix="library")
"""
    for identity in ("first", "second"):
        app = AppTest.from_string(source).run()
        app.button(key=f"library_{identity}").click()
        app.run()
        assert not app.exception
        assert app.session_state.current_research_universe.universe_id == identity
