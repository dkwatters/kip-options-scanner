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


if __name__ == "__main__":
    unittest.main()
