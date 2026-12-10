# Parallel Development Contract v0.1

Status: proposed 2026-12-09 by the product owner (Kip), for every contributor: Kip, Codex/ChatGPT, and Claude.
Purpose: let separate workstreams move forward in this one repository without colliding, and keep a later merge of their features straightforward.

This contract adds to, and does not replace, `Architectural_Principles.md` and `Research_Intelligence_Foundation_v1.md`. Those rules still hold, in particular "RCE translates intent, not outcomes" and "AI never establishes truth."

## 1. Workstreams

| Workstream | Primary contributor | What it builds | Branch prefix |
| --- | --- | --- | --- |
| **App and research workflow** | Codex (via ChatGPT) | Streamlit screens, the Kip Research workflow, Research Universe builder, review and library, universe analysis, Research Intelligence pipeline | `ui/`, `feature/` |
| **Domain research** | ChatGPT, with Codex for any code | New research capabilities and domain studies (for example, AI-driven risk to production cryptography) | `research/` |
| **Research Council** | Claude | Multi-model council inside RCE: OpenRouter adapter, council orchestration, benchmark scoring and evaluation tools | `feature/rce-council-*` |

Kip owns priorities, approves every merge to `main`, and decides any conflict between workstreams.

## 2. Ownership map

A workstream changes only its own paths. Changing a shared path needs Kip's agreement first, recorded in the pull request description.

| Paths | Owner |
| --- | --- |
| `app.py`, `src/*_page.py`, `src/navigation.py`, `src/research_universe*.py`, `src/universe_analysis.py`, `src/research_universe_analysis.py`, Research Intelligence modules, and their tests | App and research workflow |
| New research-capability modules (a new package such as `src/research_intelligence/` or `src/domain_research/`), `docs/research/themes/` | Domain research |
| `src/rce_council.py`, `src/research_conversation/openrouter_provider.py`, `src/rce_benchmark_metrics.py`, `src/rce_benchmark_runner.py`, `config/rce_benchmark_scoring_v*.json`, `scripts/run_rce_benchmarks.py`, `scripts/council_debug_run.py`, `scripts/rescore_rce_artifacts.py`, `tests/test_rce_council.py`, `tests/test_rce_benchmark_scoring_v0_2.py`, `docs/research/POE-B007_*` | Research Council |
| **Shared:** `src/research_conversation/__init__.py` (the RCE provider interface and data model), `src/research_conversation/openai_provider.py`, `requirements.txt`, `.github/workflows/`, `config/` files other than the scoring rubrics, this contract | All, by agreement |

## 3. Data contract: the research result

Every research capability that proposes companies returns the existing **RCE response** (`ResearchConversationResponse`, schema `rce-response-schema-v0.1`). Each candidate in `candidate_securities` carries at least:

| Field | Meaning |
| --- | --- |
| `ticker` | Listing symbol |
| `company_name` | Company name |
| `inclusion_rationale` | Why it belongs, in one or two sentences |
| `subdomain` or `category` | Where it sits in the theme |
| `confidence` | 0 to 1 |

Rules:

1. **Add, never change.** A workstream may add optional fields, such as the council's `agreement_label`, `council_tier` and `start_here`. It may not rename, remove or change the meaning of an existing field.
2. **Unknown fields are ignored**, never rejected, so either side can add fields without breaking the other.
3. **A breaking change requires a new schema version** (`rce-response-schema-v0.2`), agreed in advance, with both versions readable during the transition.
4. **A live result is never silently replaced by mock data.** A failure is reported as a failure.

## 4. Handshake: how the workstreams connect

- **Research providers plug in through one interface.** Anything that answers a research question with candidate companies implements `ResearchConversationProvider.interpret(request) -> ResearchConversationResponse`. The OpenAI provider, the mock, the OpenRouter adapter and the council already do. A new research capability that implements it can be used by the app, scored by the benchmark runner, and later seated on the council with no further integration work.
- **Domain findings enter through an agreed door, never by editing another workstream's logic.** The candidate doors, decided when needed:
  - a **thesis input** on the research request (the user's or a study's view, passed as context);
  - an **expert answer key** (a benchmark fixture) used to grade research quality;
  - a **new provider** (see above).
- **The app does not depend on how a provider works inside.** It selects a provider by name (`RCE_PROVIDER`) and reads the research result.

## 5. Working process

1. Each workstream works on its own branch and opens small pull requests to `main`.
2. Only one pull request merges at a time. Before merging, the other open branches update from `main` and re-run the tests.
3. Automated checks must pass, or a failure must be shown to exist on `main` already and be named in the pull request.
4. Kip approves every merge. No contributor merges its own work to `main`.
5. **Repository-wide renames** (for example, renaming the product to KW Research) go in their own pull request, made when no other branch is open.
6. Every change to scoring or answer keys gets a new version number. Old versions stay, so earlier results remain comparable.
7. **No paid model runs without an agreed purpose and pass bar** (the product owner's standing rule).

## 6. Status at adoption

- `main` at a876f91 (2026-12-03, UI workflow merge, PR #8). Known: two failing tests in `tests/test_research_universe_streamlit.py` (manual-add flows), which predate this contract and belong to the app workstream.
- Open: PR #9, `feature/rce-council-v1` (Research Council v0.2, scoring v0.2). Not merged; under evaluation.
- Planned: the KW Research rename; new research capabilities from the domain research workstream.
