"""The council and OpenRouter providers inside the app's real research paths (offline, fake models)."""
from __future__ import annotations

import json
import unittest

from src.research_conversation import ResearchConversationService
from src.research_conversation.openrouter_provider import (
    UNSUPPORTED_ENRICHMENT_MESSAGE, OpenRouterResearchConversationProvider,
)
from src.research_universe_enrichment import ResearchUniverseEnrichmentRequestV01, ResearchUniverseEnrichmentService
from tests.test_rce_council import CLAUDE, QUESTION, FakeOpenRouter, _council
from tests.test_research_universe_enrichment import _context


class LaunchResearchPathTest(unittest.TestCase):
    """app.py start_research_conversation: ResearchConversationService.interpret."""

    def test_council_result_reaches_the_app_with_its_fields(self):
        service = ResearchConversationService(_council(FakeOpenRouter()), confidence_threshold=0.6)
        response = service.interpret(QUESTION, context={"selected_research_path": None})
        self.assertFalse(response.errors)
        self.assertEqual(response.metadata.provider_name, "council")
        self.assertFalse(response.metadata.fallback_used)
        first = response.structured_response["candidate_securities"][0]
        for field in ("council_tier", "agreement_label", "independent_agreement_label", "start_here", "council_rank"):
            self.assertIn(field, first)
        json.dumps(response.structured_response, default=str)  # the app stores it in session state

    def test_council_failure_is_shown_not_replaced_with_mock(self):
        client = FakeOpenRouter(failing={"test/claude", "test/gpt"})
        response = ResearchConversationService(_council(client), confidence_threshold=0.6).interpret(QUESTION)
        self.assertTrue(response.errors)
        self.assertFalse(response.metadata.fallback_used)


class ResearchLaunchpadPathTest(unittest.TestCase):
    """research_universe_builder_page._provider_suggestions: context-aware enrichment."""

    def _enrich(self, provider):
        return ResearchUniverseEnrichmentService(provider).enrich(ResearchUniverseEnrichmentRequestV01(_context()))

    def test_single_openrouter_model_fails_cleanly_instead_of_crashing(self):
        client = FakeOpenRouter()
        result = self._enrich(OpenRouterResearchConversationProvider(CLAUDE, client=client, label="claude"))
        self.assertEqual(result.candidates, ())
        self.assertIn(UNSUPPORTED_ENRICHMENT_MESSAGE, result.provider_response.errors)
        self.assertEqual(client.calls, [])  # no model call, no cost

    def test_council_fails_cleanly_without_calling_any_model(self):
        client = FakeOpenRouter()
        result = self._enrich(_council(client))
        self.assertEqual(result.candidates, ())
        self.assertIn(UNSUPPORTED_ENRICHMENT_MESSAGE, result.provider_response.errors)
        self.assertEqual(client.calls, [])


class PathRoutingTest(unittest.TestCase):
    """With the council selected, only Launch Research uses it; the Launchpad keeps its own provider."""

    ENV = {"RCE_PROVIDER": "council-lenses", "OPENROUTER_API_KEY": "test-key"}

    def _factory(self, env, client):
        from unittest import mock

        from src.research_conversation import create_research_conversation_provider

        with mock.patch("src.rce_council.build_default_council", return_value=_council(client)):
            return create_research_conversation_provider(env)

    def test_launch_research_goes_to_the_council(self):
        client = FakeOpenRouter()
        router = self._factory(self.ENV, client)
        response = ResearchConversationService(router, confidence_threshold=0.6).interpret(QUESTION)
        self.assertEqual(response.metadata.provider_name, "council")
        self.assertTrue(client.calls)

    def test_launchpad_defaults_to_openai_not_the_council(self):
        from src.research_conversation.openai_provider import OpenAIResearchConversationProvider

        router = self._factory(self.ENV, FakeOpenRouter())
        request = ResearchUniverseEnrichmentRequestV01(_context()).provider_request()
        self.assertIsInstance(router.provider_for(request), OpenAIResearchConversationProvider)

    def test_real_launchpad_function_uses_explicit_mock_and_never_calls_the_council(self):
        import os
        from unittest import mock

        from src import research_universe_builder_page as page

        class Store:
            def __init__(self):
                self.events = []

            def append(self, *args, **kwargs):
                self.events.append((args, kwargs))

        client = FakeOpenRouter()
        env = {**self.ENV, "RCE_LAUNCHPAD_PROVIDER": "mock"}
        with mock.patch.dict(os.environ, env), \
                mock.patch("src.rce_council.build_default_council", return_value=_council(client)), \
                mock.patch("src.tradier_client.TradierClient", side_effect=RuntimeError("offline")):
            store = Store()
            page._provider_suggestions(_context(), universe_id="u-test", diagnostic_store=store)
        self.assertEqual(client.calls, [])  # the council was never asked
        diagnostics = store.events[0][1]["payload"]["provider_diagnostics"]
        self.assertEqual(diagnostics["active_provider_name"], "mock")
        self.assertEqual(diagnostics["prompt_version"], "rce-context-aware-universe-enrichment-v0.1")

    def test_misspelled_rce_provider_still_falls_to_mock_pre_existing_behavior(self):
        # Pre-existing on main and left unchanged here because the factory default is shared with
        # the app. Recorded so a future change to reject unknown names is a deliberate decision.
        from src.research_conversation import MockResearchConversationProvider, create_research_conversation_provider

        self.assertIsInstance(create_research_conversation_provider({"RCE_PROVIDER": "councl"}),
                              MockResearchConversationProvider)

    def test_unknown_launchpad_provider_is_rejected(self):
        with self.assertRaises(ValueError):
            self._factory({**self.ENV, "RCE_LAUNCHPAD_PROVIDER": "council"}, FakeOpenRouter())


if __name__ == "__main__":
    unittest.main()
