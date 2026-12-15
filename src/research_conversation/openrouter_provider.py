"""OpenRouter-backed RCE provider: one adapter for Claude, GPT, DeepSeek and others.

OpenRouter exposes an OpenAI-compatible Chat Completions endpoint, so this adapter
reuses the official ``openai`` SDK with a different base URL. It reuses the exact
RCE system prompt, user prompt and structured-response parser of the OpenAI
provider so that single-model results are comparable across vendors.

There is deliberately no mock fallback here: a failed call is reported as failed.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from src.research_conversation import (
    ProviderMetadata,
    RCE_PARSER_MODE,
    RCE_SCHEMA_VERSION,
    ResearchConversationRequest,
    ResearchConversationResponse,
    empty_research_conversation_structure,
    rce_candidate_count,
    utc_now,
    with_rce_diagnostics,
)
from src.research_conversation.openai_provider import (
    OpenAIResearchConversationProvider,
    RCE_CONTEXT_AWARE_ENRICHMENT_PROMPT_VERSION,
    RCE_SYSTEM_PROMPT,
    parse_structured_response,
)


OPENROUTER_PROVIDER_NAME = "openrouter"
OPENROUTER_API_KEY_ENV = "OPENROUTER_API_KEY"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_APP_TITLE = "Kip Research Council"
LIVE_OPENROUTER_PROVIDER_VERIFICATION_MARKER = "LIVE_OPENROUTER_RCE_RESPONSE"
# Reasoning models spend part of this budget on hidden "thinking" before the visible
# answer. 8,000 was too small in the first live run (2026-12-09): GPT-5.4 mini's JSON
# was cut off and DeepSeek returned nothing. The per-question council cost cap still
# bounds spend.
DEFAULT_OPENROUTER_MAX_OUTPUT_TOKENS = 32000

# Council members are matched by tier (mid-tier from each vendor) so that a
# council win cannot simply be one stronger model carrying weaker ones.
COUNCIL_MEMBER_MODELS: dict[str, str] = {
    "claude": "anthropic/claude-sonnet-5.5",
    # GPT-5.4 (not mini) since 2026-12-09: the closest tier match to Claude Sonnet 5.5.
    "gpt": "openai/gpt-5.4",
    "deepseek": "deepseek/deepseek-v4.1-flash",
}

# List prices in USD per million tokens, checked 2026-12-03 on openrouter.ai model
# pages. They are estimates for budgeting only: when OpenRouter returns an actual
# ``usage.cost`` for a call, that figure is used instead. DeepSeek varies by
# upstream host; the conservative (higher) end of the posted range is used.
OPENROUTER_PRICES_USD_PER_MTOK: dict[str, dict[str, float]] = {
    "anthropic/claude-sonnet-5.5": {"input": 2.00, "output": 10.00},
    "openai/gpt-5.4": {"input": 2.50, "output": 15.00},
    "openai/gpt-5.4-mini": {"input": 0.75, "output": 4.50},
    "deepseek/deepseek-v4.1-flash": {"input": 0.45, "output": 1.80},
}

_FENCE_PATTERN = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class OpenRouterCallError(RuntimeError):
    """Raised when an OpenRouter call fails or returns unusable output.

    ``record`` carries the call's usage and cost when tokens were spent, so a failed
    call still counts toward the run's cost.
    """

    def __init__(self, message: str, record: "ChatCallRecord | None" = None):
        super().__init__(message)
        self.record = record


@dataclass
class ChatCallRecord:
    """One model call, kept for the run record and cost accounting."""

    role: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None
    cost_source: str = "none"
    latency_seconds: float | None = None
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cost_usd": self.cost_usd,
            "cost_source": self.cost_source,
            "latency_seconds": self.latency_seconds,
            "error": self.error,
            **self.extra,
        }


def estimate_openrouter_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    rates = OPENROUTER_PRICES_USD_PER_MTOK.get(model)
    if not rates:
        return None
    return round(
        (max(0, input_tokens) * rates["input"] + max(0, output_tokens) * rates["output"])
        / 1_000_000,
        6,
    )


def extract_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from model text, tolerating code fences or a preamble."""
    cleaned = _FENCE_PATTERN.sub("", (text or "").strip()).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise OpenRouterCallError("Model output contained no JSON object.")
        try:
            parsed = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as error:
            raise OpenRouterCallError(f"Model output was not valid JSON: {error.msg}") from error
    if not isinstance(parsed, dict):
        raise OpenRouterCallError("Model output JSON root must be an object.")
    return parsed


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


UNSUPPORTED_ENRICHMENT_MESSAGE = (
    "This provider does not support the Research Launchpad's context-aware enrichment. "
    "Use RCE_PROVIDER=openai for the Launchpad; the council and OpenRouter models work in Launch Research."
)


def _unsupported_request_response(provider_name: str, model_name: str, request: ResearchConversationRequest) -> ResearchConversationResponse:
    response = ResearchConversationResponse(
        metadata=ProviderMetadata(
            provider_name=provider_name,
            model_name=model_name,
            prompt_version=request.prompt_version,
            request_timestamp=request.request_timestamp,
            response_timestamp=utc_now(),
            provider_error_type="UnsupportedRequest",
            provider_error_message=UNSUPPORTED_ENRICHMENT_MESSAGE,
        ),
        structured_response=empty_research_conversation_structure(request.original_question),
        confidence=None,
        raw_response=None,
        errors=[UNSUPPORTED_ENRICHMENT_MESSAGE],
        warnings=[],
    )
    return with_rce_diagnostics(response)


class OpenRouterResearchConversationProvider:
    """RCE provider for any OpenRouter model, plus a JSON helper for council roles."""

    provider_name = OPENROUTER_PROVIDER_NAME

    def __init__(
        self,
        model_name: str,
        api_key: str | None = None,
        client: Any | None = None,
        max_output_tokens: int | None = DEFAULT_OPENROUTER_MAX_OUTPUT_TOKENS,
        label: str | None = None,
        clock: Any | None = None,
        lens: str | None = None,
    ):
        if not model_name:
            raise ValueError("An OpenRouter model id is required, e.g. anthropic/claude-sonnet-5.5.")
        self.model_name = model_name
        self.api_key = api_key
        self.client = client
        self.max_output_tokens = max_output_tokens
        self.label = label or model_name
        self._clock = clock
        # Optional research lens: an extra instruction appended to the RCE user prompt.
        self.lens = lens

    # -- low-level call -------------------------------------------------------------
    def _build_client(self) -> Any:
        if not self.api_key:
            raise OpenRouterCallError(
                f"{OPENROUTER_API_KEY_ENV} is not configured; no fallback is used."
            )
        from openai import OpenAI

        return OpenAI(
            api_key=self.api_key,
            base_url=OPENROUTER_BASE_URL,
            default_headers={"X-Title": OPENROUTER_APP_TITLE},
        )

    def _now(self) -> float:
        if self._clock is not None:
            return self._clock()
        from time import perf_counter

        return perf_counter()

    def chat(self, system: str, user: str, *, role: str) -> tuple[str, ChatCallRecord, Any]:
        """Send one chat request. Returns (text, call record, raw response)."""
        record = ChatCallRecord(role=role, model=self.model_name)
        started = self._now()
        if self.client is None:
            self.client = self._build_client()
        arguments: dict[str, Any] = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            # OpenRouter-specific: return the actual billed cost in ``usage.cost``.
            "extra_body": {"usage": {"include": True}},
        }
        if self.max_output_tokens is not None:
            arguments["max_tokens"] = self.max_output_tokens
        try:
            raw = self._create(arguments)
        except Exception as error:  # noqa: BLE001 - recorded and re-raised as a typed error
            record.latency_seconds = max(0.0, self._now() - started)
            record.error = f"{type(error).__name__}: {error}"
            # No response came back, so there is no usage to price. OpenRouter bills
            # completed generations; a request that errors before returning is treated as $0.
            # (A client-side timeout on a generation that finished upstream could still be billed;
            # the OpenRouter key's spending limit is the backstop for that case.)
            record.cost_usd, record.cost_source = 0.0, "no_response_assumed_zero"
            raise OpenRouterCallError(record.error, record) from error
        record.latency_seconds = max(0.0, self._now() - started)
        choices = _get(raw, "choices") or []
        message = _get(choices[0], "message") if choices else None
        text = _get(message, "content") if message is not None else None
        usage = _get(raw, "usage") or {}
        record.input_tokens = int(_get(usage, "prompt_tokens", 0) or 0)
        record.output_tokens = int(_get(usage, "completion_tokens", 0) or 0)
        details = _get(usage, "completion_tokens_details") or {}
        record.reasoning_tokens = int(_get(details, "reasoning_tokens", 0) or 0)
        reported_cost = _get(usage, "cost")
        if isinstance(reported_cost, (int, float)):
            record.cost_usd, record.cost_source = float(reported_cost), "openrouter_reported"
        else:
            record.cost_usd = estimate_openrouter_cost(
                self.model_name, record.input_tokens, record.output_tokens
            )
            record.cost_source = "list_price_estimate" if record.cost_usd is not None else "unknown"
        finish_reason = _get(choices[0], "finish_reason") if choices else None
        record.extra["finish_reason"] = finish_reason
        if finish_reason == "length":
            limit = self.max_output_tokens
            record.error = (
                f"Model stopped at the output limit ({limit} tokens, {record.reasoning_tokens} of them "
                "spent thinking) before finishing its answer."
            )
            raise OpenRouterCallError(record.error, record)
        if not text:
            record.error = f"Model returned an empty message (finish_reason={finish_reason})."
            raise OpenRouterCallError(record.error, record)
        return str(text), record, raw

    def _create(self, arguments: dict[str, Any]) -> Any:
        """Call the SDK. If a model rejects JSON mode, retry once without it."""
        try:
            return self.client.chat.completions.create(**arguments)
        except Exception as error:  # noqa: BLE001
            message = str(error).casefold()
            if "response_format" in message or "json_object" in message:
                retry = {k: v for k, v in arguments.items() if k != "response_format"}
                return self.client.chat.completions.create(**retry)
            raise

    def complete_json(self, system: str, user: str, *, role: str) -> tuple[dict[str, Any], ChatCallRecord]:
        """Run one council-role call and return its parsed JSON object."""
        text, record, _ = self.chat(system, user, role=role)
        try:
            return extract_json_object(text), record
        except OpenRouterCallError as error:
            record.error = str(error)
            raise OpenRouterCallError(str(error), record) from error

    # -- capabilities ---------------------------------------------------------------
    @staticmethod
    def supported_prompt_versions(request: ResearchConversationRequest | None = None) -> set[str]:
        """Answer types this provider produces. Context-aware enrichment (Research Launchpad)
        needs per-company discovery lenses and evidence, which only the OpenAI provider builds."""
        version = getattr(request, "prompt_version", None)
        return {version} if version and version != RCE_CONTEXT_AWARE_ENRICHMENT_PROMPT_VERSION else set()

    supports_context_aware_enrichment = False

    # -- RCE provider protocol ------------------------------------------------------
    def interpret(self, request: ResearchConversationRequest) -> ResearchConversationResponse:
        if request.prompt_version not in self.supported_prompt_versions(request):
            # Fail as a normal failed response (never raise, never mock), so a screen that
            # asks for an unsupported answer type shows an error instead of crashing.
            return _unsupported_request_response(self.provider_name, self.model_name, request)
        user_prompt = OpenAIResearchConversationProvider._user_prompt(None, request)  # stateless
        if self.lens:
            user_prompt += (
                "\n\nRESEARCH LENS FOR THIS ANSWER (apply it when choosing and ranking companies; "
                "keep the same output format):\n" + self.lens
            )
        try:
            text, record, raw = self.chat(RCE_SYSTEM_PROMPT, user_prompt, role="rce_interpret")
            structured_response, warnings, errors = parse_structured_response(
                text, request.original_question
            )
            if not errors:
                structured_response["provider_verification_marker"] = (
                    LIVE_OPENROUTER_PROVIDER_VERIFICATION_MARKER
                )
            raw_response = {
                "model": self.model_name,
                "output_text": text,
                "usage": {
                    "input_tokens": record.input_tokens,
                    "output_tokens": record.output_tokens,
                    "reasoning_tokens": record.reasoning_tokens,
                },
                "estimated_cost_usd": record.cost_usd,
                "call_records": [record.as_dict()],
            }
            response = ResearchConversationResponse(
                metadata=ProviderMetadata(
                    provider_name=self.provider_name,
                    model_name=self.model_name,
                    prompt_version=request.prompt_version,
                    request_timestamp=request.request_timestamp,
                    response_timestamp=utc_now(),
                    latency_seconds=record.latency_seconds,
                    raw_candidate_count=rce_candidate_count(structured_response),
                    parser_mode=RCE_PARSER_MODE,
                    schema_version=RCE_SCHEMA_VERSION,
                ),
                structured_response=structured_response,
                confidence=structured_response.get("confidence"),
                raw_response=raw_response,
                errors=[error.replace("OpenAI response", "Model response") for error in errors],
                warnings=warnings,
            )
        except Exception as error:  # noqa: BLE001 - surfaced as a failed response, never mocked
            failed_record = getattr(error, "record", None)
            response = ResearchConversationResponse(
                metadata=ProviderMetadata(
                    provider_name=self.provider_name,
                    model_name=self.model_name,
                    prompt_version=request.prompt_version,
                    request_timestamp=request.request_timestamp,
                    response_timestamp=utc_now(),
                    provider_error_type=type(error).__name__,
                    provider_error_message=str(error),
                    provider_http_status=getattr(error, "status_code", None),
                ),
                structured_response=empty_research_conversation_structure(
                    request.original_question
                ),
                confidence=None,
                # Keep the failed call's usage so its cost still counts.
                raw_response=(
                    {
                        "model": self.model_name,
                        "usage": {
                            "input_tokens": failed_record.input_tokens,
                            "output_tokens": failed_record.output_tokens,
                            "reasoning_tokens": failed_record.reasoning_tokens,
                        },
                        "estimated_cost_usd": failed_record.cost_usd,
                        "call_records": [failed_record.as_dict()],
                    }
                    if failed_record is not None
                    else None
                ),
                errors=[str(error)],
                warnings=[],
            )
        return with_rce_diagnostics(response)
