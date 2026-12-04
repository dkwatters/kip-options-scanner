from streamlit.testing.v1 import AppTest

from test_universe_analysis_streamlit import APP, _comparison


def test_distribution_filters_without_changing_original_rank():
    fixture = APP.replace(
        '"volatility_state": "moderate",',
        '"volatility_state": "high" if ticker == "PANW" else "moderate",',
    )
    app = AppTest.from_string(fixture).run(timeout=15)
    assert not app.exception
    before = _comparison(app)[["Ticker", "Rank"]].to_dict("records")
    next(x for x in app.selectbox if x.label == "View").select("Volatility")
    app.run(timeout=15)
    next(x for x in app.selectbox if x.label == "Filter by category").select("High")
    app.run(timeout=15)
    assert _comparison(app)[["Ticker", "Rank"]].to_dict("records") == [
        {"Ticker": "PANW", "Rank": 2}
    ]
    next(x for x in app.button if x.label == "Clear category filter").click()
    app.run(timeout=15)
    assert _comparison(app)[["Ticker", "Rank"]].to_dict("records") == before
    assert app.session_state["active_universe_analysis_run"].requested_constituent_count == 4


def test_suggested_name_is_editable_and_survives_other_changes(monkeypatch, tmp_path):
    monkeypatch.setenv("RESEARCH_SQLITE_PATH", str(tmp_path / "research.sqlite"))
    app = AppTest.from_string('''
from pathlib import Path
from src.research_universe_builder_page import render_research_universe_builder
render_research_universe_builder(root=Path("."))
''').run(timeout=15)
    next(x for x in app.text_area if x.label == "What are you interested in researching?").set_value("Research cloud infrastructure")
    app.run(timeout=15)
    title = next(x for x in app.text_input if x.label == "Research Universe name")
    assert title.value == "Cloud infrastructure"
    title.set_value("My cloud study")
    app.run(timeout=15)
    next(x for x in app.text_input if x.label == "Ticker symbols").set_value("MSFT")
    app.run(timeout=15)
    assert next(x for x in app.text_input if x.label == "Research Universe name").value == "My cloud study"
    assert any(x.value == "Ready to launch" for x in app.subheader)
    assert not app.exception


def test_ticker_only_has_launchable_suggested_name(monkeypatch, tmp_path):
    monkeypatch.setenv("RESEARCH_SQLITE_PATH", str(tmp_path / "research.sqlite"))
    app = AppTest.from_string('''
from pathlib import Path
from src.research_universe_builder_page import render_research_universe_builder
render_research_universe_builder(root=Path("."))
''').run(timeout=15)
    next(x for x in app.text_input if x.label == "Ticker symbols").set_value("MSFT")
    app.run(timeout=15)
    assert next(x for x in app.text_input if x.label == "Research Universe name").value == "MSFT research"
    assert not next(x for x in app.button if x.label == "Launch Research").disabled


def test_question_beginning_with_which_generates_a_launchable_name(monkeypatch, tmp_path):
    monkeypatch.setenv("RESEARCH_SQLITE_PATH", str(tmp_path / "research.sqlite"))
    app = AppTest.from_string("""
from src.research_universe_builder_page import render_research_universe_builder
render_research_universe_builder()
""").run()
    app.text_area[0].set_value("Which companies supply networking equipment for AI data centers?")
    app.run()
    assert not app.exception
    assert next(widget for widget in app.text_input if widget.label == "Research Universe name").value
    assert not next(widget for widget in app.button if widget.label == "Launch Research").disabled
