# Parallel Development Contract v0.2

Status: proposed 2026-12-09 by the product owner (Kip), for every contributor: Kip, Codex/ChatGPT, and Claude. Revised to v0.2 on 2026-12-15 after the Codex/ChatGPT review of PRs #9 and #10 (changes listed at the end). It is binding once Kip merges it.
Purpose: let separate workstreams move forward in this one repository without colliding, and keep a later merge of their features straightforward.

This contract adds to, and does not replace, `Architectural_Principles.md` and `Research_Intelligence_Foundation_v1.md`. Those rules still hold, in particular "RCE translates intent, not outcomes" and "AI never establishes truth."

## 1. Workstreams

| Workstream | Primary contributor | What it builds | Branch prefix |
| --- | --- | --- | --- |
| **App and research workflow** | Codex (via ChatGPT) | Streamlit screens, the Kip Research workflow, Research Universe builder and Launchpad, review and library, universe analysis, Research Intelligence pipeline | `ui/`, `feature/`, `fix/` |
| **Domain research** | ChatGPT, with Codex for any code | New research capabilities and domain studies (for example, AI-driven risk to production cryptography) | `research/` |
| **Research Council** | Claude | Multi-model council inside RCE: OpenRouter adapter, council orchestration, benchmark scoring and evaluation tools | `feature/rce-council-*` |

Kip owns priorities and architectural decisions, approves every merge to `main`, and decides any conflict between workstreams.

## 2. Ownership map

A workstream changes only its own paths. Changing a shared path, or a path not listed here, needs Kip's agreement first, recorded in the pull request description.

| Paths | Owner |
| --- | --- |
| `app.py`, `src/*_page.py`, `src/navigation.py`, `src/research_universe*.py`, `src/universe_analysis.py`, `src/research_universe_analysis.py`, existing Research Intelligence modules, and their tests | App and research workflow |
| `src/domain_research/` (new package, reserved), `docs/research/themes/` | Domain research |
| `src/rce_council.py`, `src/rce_contribution_report.py`, `src/rce_ticker_check.py`, `src/research_conversation/openrouter_provider.py`, `src/rce_benchmark_metrics.py`, `config/rce_benchmark_scoring_v*.json`, `scripts/run_rce_benchmarks.py`, `scripts/council_debug_run.py`, `scripts/council_contribution_report.py`, `scripts/rescore_rce_artifacts.py`, `scripts/check_research_tickers.py`, `scripts/blind_grade.py`, `scripts/forward_log.py`, `tests/test_rce_council*.py`, `tests/test_rce_lens_milestone.py`, `tests/test_rce_contribution_report.py`, `tests/test_rce_benchmark_scoring_v0_2.py`, `docs/research/POE-B007_*` | Research Council |
| `src/rce_benchmark_runner.py` | Research Council, but an **integration boundary**: changes are announced on the PR to the other workstreams |
| **Shared:** `src/research_conversation/__init__.py` (the RCE provider interface, data model and provider factory), `src/research_conversation/openai_provider.py`, `requirements.txt`, `.github/workflows/`, `config/` files other than the scoring rubrics, this contract | All, by agreement recorded in the PR |

## 3. Data contract: the research result

Every research capability that proposes companies returns the existing **RCE response** (`ResearchConversationResponse`, schema `rce-response-schema-v0.1`). Each candidate in `candidate_securities` carries at least:

| Field | Meaning |
| --- | --- |
| `ticker` | Listing symbol (non-US listings say so, with exchange and identity handled explicitly) |
| `company_name` | Company name |
| `inclusion_rationale` | Why it belongs, in one or two sentences |
| `subdomain` or `category` | Where it sits in the theme |
| `confidence` | 0 to 1, under agreed semantics. Analyst scores (for example 1 to 5 criteria scores) are not converted into it. |

Rules:

1. **Add, never change.** A workstream may add optional fields, such as the council's `agreement_label`, `council_tier` and `start_here`. It may not rename, remove or change the meaning of an existing field.
2. **Consumers ignore unknown fields** and never reject them. Keeping added fields through storage and reloading is guaranteed only where a round-trip test covers it.
3. **The request and the response are both versioned contracts.** A breaking change to either needs a new version, agreed in advance, with both versions readable during the transition. Neither side changes the shared request until the thesis-input design (section 4) is agreed.
4. **A live result is never silently replaced by mock data.** A failure is reported as a failure. Known exception, pre-existing and recorded by a test: an unrecognized `RCE_PROVIDER` value falls back to the mock. Changing that is a separate decision for Kip.
5. **Commercial or thematic scores are a separate artifact**, with their own contract. They are not packed into candidate `confidence` or ranking.

## 4. Handshake: how the workstreams connect

### Two research paths in the app

| Path | Request | Provider |
| --- | --- | --- |
| **Launch Research** | Standard RCE request | `RCE_PROVIDER` (`openai`, `mock`, `openrouter` or a council variant) |
| **Research Launchpad** | Context-aware enrichment request | Unchanged OpenAI path. When `RCE_PROVIDER` selects OpenRouter or the council, the factory routes Launchpad requests to `RCE_LAUNCHPAD_PROVIDER` (`openai` by default, or `mock`) and rejects any other value. |

### Capability-specific interfaces

| Capability | Must provide |
| --- | --- |
| **Research provider** (base) | `provider_name`, `model_name`, `interpret(request) -> ResearchConversationResponse` |
| **Launchpad provider** | Handles the context-aware enrichment prompt, or returns a clean failed response without calling a model. The OpenRouter adapter and the council do the latter. |
| **Council seat** | Everything a research provider does, plus `label`, `complete_json(system, user, role) -> (dict, call_record)` with cost and token usage, and an optional `lens` |
| **Benchmark provider** | A live verification marker registered in `LIVE_PROVIDER_MARKERS`, an entry in the runner's `create_provider`, and never a mock fallback |

A new capability states which of these it implements, and each has a compatibility test.

### Domain findings

Domain findings enter through an agreed door, never by editing another workstream's logic:

- **A structured research brief / thesis input** is the preferred first door. It covers intent, hypotheses, scope and exclusions, evidence requirements and open questions. It precedes candidate discovery and is useful with or without the council. Its design must be agreed before any change to the shared request.
- **An expert answer key** (a benchmark fixture). It must be independently authored and frozen, never generated from the model outputs being judged, and its scope must match the benchmark question exactly.
- **A new provider**, only if it really implements the candidate-discovery interface above. Deeper assessment gets its own artifact and contract.

The app does not depend on how a provider works inside. It selects a provider by name and reads the research result.

## 5. Working process

1. Each workstream works on its own branch and opens small pull requests to `main`.
2. **One merge at a time.** After each merge, the remaining open branches update from `main` and re-run their tests before the next merge. Branches don't all need updating before the first merge.
3. Automated checks must pass, or a failure must be shown to exist on `main` already and be named in the pull request.
4. **Kip approves every merge** and records the accepted release commit. No contributor merges its own work, force-pushes a shared branch, or deletes a branch without Kip's approval.
5. **Each agent works in its own local working directory** (a separate clone or `git worktree`), never in another agent's folder.
6. **Repository-wide renames** (for example, renaming the product to KW Research) go in their own pull request, made when no other branch is open.
7. Every change to scoring or answer keys gets a new version number. Old versions stay, so earlier results remain comparable.
8. **Paid model runs need an agreed purpose, budget and pass bar** before they start (the product owner's standing rule).
   - The council's `max_cost_usd` is a **soft stop between stages**, not a ceiling. A run can end above it by up to about one stage.
   - The hard ceiling is the spending limit on the provider key (for example, an OpenRouter key credit limit).
9. **Benchmark results record the experiment identity:** provider, full model identity (for the council: version, every seat's model, referee and variant), prompt version and scoring version. Use a new run label for each setup. `--resume` refuses a label recorded with a different setup.

## 6. Scope note for domain research

The Dec 9 ChatGPT study (cryptographic modernization and crypto agility) **includes post-quantum migration**. Kip's proposed council question about AI-driven risk to production cryptography **explicitly excludes quantum computing**. They are related but different scopes. The Dec 9 candidates are research hypotheses, not an answer key for the non-quantum question, unless a separate scope check says otherwise.

## 7. Status

- `main` at a876f91 (2026-12-03, PR #8). Two failing tests in `tests/test_research_universe_streamlit.py` (manual-add flows) predate this contract. The proposed fix is PR #11 (app workstream); it passes locally in the council workstream's environment, and CI validation is pending.
- Open: PR #9, `feature/rce-council-v1`. Opt-in and off by default, with Codex review findings addressed on Dec 15. Not merged.
- Planned, deferred: the council results display, the KW Research rename, the domain research brief.

## Changes from v0.1 (Dec 15, 2026)

- Two app research paths, with Launchpad routing, documented.
- The single provider interface split into capability-specific interfaces.
- Ownership: `src/domain_research/` reserved for domain research. Existing Research Intelligence modules stay with the app. All council files listed. Benchmark runner marked as an integration boundary.
- Unknown fields: ignored by consumers, preserved only where tested. Request and response both versioned. Confidence semantics and separate scoring artifacts added.
- Process: update after each merge (not all before the first), separate working directories, no force-push or branch deletion, release commit recorded.
- Budgets: soft stop versus hard ceiling. Benchmarks record experiment identity.
- Scope note on post-quantum versus non-quantum cryptography research.
