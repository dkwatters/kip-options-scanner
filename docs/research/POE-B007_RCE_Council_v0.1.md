# POE-B007 — RCE Research Council v0.1 → v0.2

Status: implemented; offline automated acceptance PASS (scripted fake model responses). No live model call has been made. Live acceptance and the four-way benchmark comparison are pending an OpenRouter key and the product owner's go-ahead.

Nothing here claims the council produces better research. That is the question the benchmark comparison exists to answer.

## Product question

The research engine (RCE) answers "Which companies belong in this investment theme, ranked, and why?" with one model. Does a council of three models that check each other's work, plus a separate referee, score higher than the best single model on the 17 human-curated RCE benchmarks, at a cost worth paying?

## What was in place before this release

- A provider-agnostic RCE interface (`interpret(request) -> response`) with one live provider (OpenAI, gpt-4.1-mini) and a deterministic mock.
- The "multi-stage" RCE workflow (interpret, plan, build, review, present) runs as **one prompt to one model**. Its "Universe Review" is the same model reviewing its own list, not peer review.
- The benchmark runner accepted only `openai` and `mock`.
- Entity validation checked ticker format, duplicates and missing names only.

## What this release adds

| Part | Agent? | File | What it does |
| --- | --- | --- | --- |
| OpenRouter adapter | n/a | `src/research_conversation/openrouter_provider.py` | One adapter for any OpenRouter model, reusing the exact RCE system prompt, user prompt and parser so single-model results stay comparable. Records tokens and cost per call (OpenRouter's reported cost when returned, else list-price estimate). No mock fallback. |
| Researcher agents (3) | Yes | `src/rce_council.py` | Claude Sonnet 5.5, GPT-5.4 mini, DeepSeek V4.1 Flash. Each drafts independently with the standard RCE prompt, in parallel. |
| Critique round | No, a step | `src/rce_council.py` | Each researcher reviews the other researchers' lists: what to remove and what is missing. |
| Revision | No, a step | `src/rce_council.py` | Each researcher that received feedback fixes its own list once. Skipped when the critiques suggest no changes. |
| Fact-check rules | No | `fact_check_candidates` | Deterministic: drops malformed or missing tickers, missing company names and duplicates. |
| Agreement count | No | `count_agreement` | Code counts how many researchers named each ticker. |
| Referee agent | Yes | `src/rce_council.py` | A separate model ranks the combined candidates and lists unresolved disagreements. |
| Run record | No | `raw_response["council_record"]` | Every draft, critique, revision, fact-check removal, referee decision, warning, stop reason, token count and cost. |

The council implements the same `interpret` protocol as every RCE provider, so the app (`RCE_PROVIDER=council`) and the benchmark runner use it without special handling.

## Guardrails, enforced in code

- **No mock fallback.** A failed call is recorded as failed. The benchmark runner rejects any response without the provider's live verification marker (`LIVE_OPENROUTER_RCE_RESPONSE`, `LIVE_RCE_COUNCIL_RESPONSE`).
- **Minimum two researchers.** One researcher may fail and the run continues, recorded; with fewer than two the run fails.
- **The referee cannot invent companies.** Any ticker no researcher named is removed and recorded as a warning. If the referee leaves out a company every researcher named, that is recorded too.
- **The referee cannot change agreement.** Agreement labels ("3 of 3") come from code, not from the referee.
- **One critique round, one revision.** The process always finishes.
- **Cost cap per question** (default $1.00, `RCE_COUNCIL_MAX_COST_USD`). Reached before the critique: the critique and revision are skipped and recorded. Reached before the referee: the run stops with an error rather than returning an unrefereed answer.
- A failed revision keeps that researcher's draft and records why.

## Decisions and rejected alternatives

- **One adapter through OpenRouter** rather than three vendor SDKs: one key, one billing account, and a model swap is a configuration change. Accepted cost: OpenRouter's 5.5% credit-purchase fee.
- **Chat Completions with JSON mode** rather than the OpenAI Responses API, because it is the common format across vendors. If a model rejects JSON mode, the call is retried once without it, and the output is parsed tolerantly.
- **Mid-tier model from each vendor**, so a council win cannot simply be one stronger model carrying weaker ones.
- **Referee defaults to Claude Sonnet 5.5**, which is also a researcher. This may favour Claude's list. It is configurable (`--model` for benchmark council runs, `RCE_COUNCIL_REFEREE_MODEL` in the app) and should be measured rather than assumed.
- **Interpretation, research plan and user presentation come from the first successful researcher** (Claude by default), recorded as `council.interpretation_source`. Only the candidate list is produced by the council. Merging the narrative sections was deferred.
- **Rejected for v0.1:** open-ended multi-round debate, agents rewriting their own prompts, a deterministic merge when the referee fails, and context-aware enrichment through OpenRouter (that path stays OpenAI-only).

## How to run

Offline tests (no key, no cost):

```
python -m pytest -q tests/test_rce_council.py
```

Live, after setting `OPENROUTER_API_KEY` with a spending limit on the key. Start with one benchmark in preview mode:

```
python scripts/run_rce_benchmarks.py --benchmark <id> --provider council --preview
```

The four-way comparison on all 17 benchmarks, persisted for comparison:

```
python scripts/run_rce_benchmarks.py --all --persist --provider openrouter --model anthropic/claude-sonnet-5.5 --label single-claude
python scripts/run_rce_benchmarks.py --all --persist --provider openrouter --model openai/gpt-5.4-mini --label single-gpt
python scripts/run_rce_benchmarks.py --all --persist --provider openrouter --model deepseek/deepseek-v4.1-flash --label single-deepseek
python scripts/run_rce_benchmarks.py --all --persist --provider council-no-critique --label council-vote
python scripts/run_rce_benchmarks.py --all --persist --provider council --label council-full
```

Each run prints its score and cost per benchmark plus a cost total. The Jul 13 gpt-4.1-mini baseline remains the reference.

In the app: `RCE_PROVIDER=council` (or `council-no-critique`, or `openrouter` with `RCE_OPENROUTER_MODEL`).

## Automated evidence

`tests/test_rce_council.py`, 19 tests, using a scripted fake OpenRouter client that plays three researchers and a referee, including a malformed ticker, a wrong ticker removed in critique, a missing company added in critique, and a referee that tries to add a company no researcher named. Covers:

- the adapter: parsing, live marker, reported versus estimated cost, failures reported rather than mocked, missing key, retry without JSON mode, tolerant JSON extraction;
- the rules: fact-check removals and agreement counting;
- the council: all five stages in order, final ranking and agreement labels, invented-company removal, revision deltas, cost and token totals, no-critique mode, early stop when the critiques suggest nothing, one or two failed researchers, cost cap, a referee that only invents, and a failed revision keeping the draft;
- the wiring: app factory, benchmark provider creation (key required, no mock), and a full `run_benchmark` scoring a council response with its own cost.

Full suite, local Python 3.13: 606 passed, 2 failed. The 2 failures are in `tests/test_research_universe_streamlit.py` (manual-add flows). They fail identically on `main` at a876f91 before this branch and are unrelated to this change.

## First live run and v0.2 changes (2026-12-09)

The first live runs on `ai-power-supply-chain` found an 8,000-token output limit too small for reasoning models: GPT-5.4 mini's answer was cut off and DeepSeek returned nothing. The limit was raised to 32,000, and cut-off answers are now reported as such. The next run completed every stage: 38, 24 and 50 draft companies, a substantive critique round, all three researchers revised, a referee list of 53 companies, no errors, $0.47. Three weaknesses showed up, and v0.2 addresses them:

| Weakness seen | v0.2 change |
| --- | --- |
| The referee kept 53 of about 55 companies: a merge, not a judgment. | The referee sorts companies into **core / adjacent / optional** tiers (matching the rubric's category weights), may leave weak fits out (recorded as `left_out`), and marks at most **10 "start here"** names. Code sorts the tiers, caps start-here, and places an invalid tier in optional with a warning. |
| One reviewer suggested 21 additions to one list, which bloats lists. | The critique is capped at **5 adds and 5 removes per reviewed list**, and every item needs a reason. Code enforces this; dropped extras are recorded as a warning. |
| Most "3 of 3" agreement came from researchers adopting each other's suggestions. | **Independent agreement** (counted on the fact-checked drafts, before the critique) is recorded alongside agreement after the critique. The referee sees both and is told independent agreement is stronger evidence. |

Reference point: one scored v0.1 run on this question was taken before these changes, so v0.1 and v0.2 can be compared on it.

Deferred to a separate challenger: different lenses per researcher (supply chain, revenue exposure, skeptic), so its effect can be measured on its own.

## First scored comparison and what it revealed (2026-12-09)

Same question (`ai-power-supply-chain`), same day, scoring v0.1:

| Setup | Score | Cost | Time |
| --- | --- | --- | --- |
| Council v0.2 | 0.609 | $0.49 | 244 s |
| Council v0.1 | 0.608 | $0.52 | 266 s |
| GPT-5.4 mini alone | 0.603 | $0.04 | 50 s |
| Claude Sonnet 5.5 alone | 0.489 | $0.22 | 115 s |
| gpt-4.1-mini (Jul 13 baseline, older answer key) | 0.579 | about $0.01 | 34 s |

Re-scoring the saved council record offline showed that scoring v0.1 is not a fair instrument for this comparison:

1. **Validity penalizes long lists.** Only answer-key companies can count as valid, and the total is divided by every company returned. A 53-company answer scored 0.06.
2. **Rationale is always 0.** It required a `role_summary` field that RCE never returns.
3. **Categories need an exact name match.** "Grid and T&D equipment and services" did not count for "Grid construction".

**Scoring v0.2** (`config/rce_benchmark_scoring_v0.2.json`, now the benchmark script's default; v0.1 is kept) fixes these three and leaves every weight and penalty unchanged. The same council answer scores 0.614 under v0.1 and 0.958 under v0.2. `scripts/rescore_rce_artifacts.py` re-scores any saved answer under both versions with no model calls.

**Remaining limit, and the decision it forces.** 13 of the 17 answer keys hold four or fewer scored companies, usually the two or three obvious leaders. Under fair scoring, any reasonable answer gets close to the maximum, so the four-way comparison would mostly produce ties. **No full paid comparison will run until a discriminating measure is agreed.** Candidates, cheapest first: an error-rate check (live ticker lookup: unlisted, wrong or defunct names per answer), a blind human grade of the "start here" lists, and enriched answer keys for a few questions.

The GPT seat moved from GPT-5.4 mini to GPT-5.4, the closest tier match to Claude Sonnet 5.5 (about +$0.10 per council question). All benchmark runs should now use `--persist`, so that any future scoring change can re-score them for free.

## v0.3: researcher lenses, and the tools to judge them (2026-12-09)

**Lenses** (`--provider council-lenses`, `RCE_PROVIDER=council-lenses`, or `council_debug_run.py --lenses`). Each researcher gets a fixed lens, so the members make different mistakes instead of the same ones:

| Seat | Lens |
| --- | --- |
| Claude | Supply-chain mapper: cover every layer of the value chain, including less obvious suppliers |
| GPT | Revenue follower: only companies where the theme is material to revenue; prefer pure plays |
| DeepSeek | Skeptic: concrete evidence only; cut popular-but-loose fits and speculative stories |

The critique round tells each reviewer its own lens and asks it to judge the other lists on the question, not on its lens. The referee sees every member's lens and is told that a company named by only one member may reflect that lens. With lenses off, the council behaves exactly as v0.2.

**Measurement tools (no model calls):**

- **Draft overlap**, recorded on every council run: the share of companies two researchers both named, out of all the companies either named, matched across tickers. In the first live run (no lenses) it averaged 42%.
- **`scripts/check_research_tickers.py`**: a Tradier lookup of every named company (read-only, free). It reports errors (not found, or a ticker that belongs to a different company) and non-US formats separately.
- **`scripts/blind_grade.py`**: builds a blind A/B grading sheet from two saved answers (top 10, start-here names first), keeps the answer key in a separate file, then reveals and tallies.
- **`scripts/forward_log.py`**: records a list with today's date and a theme ETF, and checks it at 1, 3 and 6 months. Forward-only, because models trained on past outcomes cannot be backtested honestly. It does not block any decision.
- **`council_debug_run.py --single MODEL`**: runs one model alone on any question, including custom questions that are not benchmarks.

### Milestone: do lenses earn the default? (agreed 2026-12-09)

Questions: `critical-infrastructure-cybersecurity`, `fintech`, and one custom question from the product owner (AI-driven risk to cryptography in production, framed apart from quantum computing). Each runs four ways: GPT-5.4 alone, Claude Sonnet 5.5 alone, the council, and the lens council. Estimated cost is about $5. All runs are saved.

Pass bar, all required:

1. Average draft overlap at or below about 34% (at least 20% below the plain council).
2. In the blind grade, the product owner prefers the lens council on at least 2 of 3 questions against the plain council, and it is no worse than the best single model on at least 2 of 3.
3. Ticker errors no higher than the plain council.
4. Benchmark score (v0.2) within 0.02 of the plain council on each benchmark question.
5. At most $1 per question, and no more than 25% above the plain council.
6. All offline tests pass.

If 1 fails, rewrite the lens prompts once (free) and re-run. If 1 passes and 2 fails, drop lenses and keep v0.2.

## App-path check before integration (2026-12-15)

The council was run offline (scripted fake models) through the app's own code, on both research entry points:

| App entry point | Result |
| --- | --- |
| **Launch Research** (`app.py`, `ResearchConversationService`) | Works. The council's ranked list arrives with its tier, agreement and start-here fields intact. No mock fallback, and a failed council run is shown as a failure. |
| **Research Launchpad** (`research_universe_builder_page.py`, context-aware enrichment) | Not supported. The Launchpad asks for a different answer type (per-company discovery lenses and evidence), which only the OpenAI provider builds. Before this fix, a single OpenRouter model **crashed the page**. Both the council and OpenRouter models now return a clear failed response, without calling any model. |

Consequence for the first integration: the council is offered for Launch Research only. The Launchpad keeps the OpenAI provider until either the council learns the enrichment format or the Launchpad picks its provider by capability (a small change on the app side). Both providers expose `supports_context_aware_enrichment = False` for that check. Tests: `tests/test_rce_council_app_paths.py`.

**Naming collision to resolve before merging:** the app already uses "Discovery Lens" (a Launchpad concept), and the council v0.3 uses "lens" for a researcher's perspective. The council's term should change (for example to "perspective") before users see both.

## Known limits and next steps

- **Fact-check is format-only.** It does not confirm that a ticker is currently listed. Wiring `candidate_identity_validation` with a live security lookup (for example, Tradier) is the next fact-check step.
- **No council view in the UI yet.** The app returns the council's ranked list through the existing RCE screens; agreement labels and the run record are in the response but not yet displayed. Deferred until the benchmark shows the council is worth keeping.
- **Prices are list-price estimates** dated 2026-12-03 when OpenRouter does not report actual cost.
- **Pending:** one live preview run, then the five persisted runs above, then an adopt-or-reject decision against the bar set in advance.

## Contribution report (Dec 15, 2026)

`scripts/council_contribution_report.py` reads a saved council run and shows who contributed what: each researcher's finds that no one else named and whether the referee kept them, the cuts and adds it suggested in the critique and which were accepted, and where every company on the final list came from. It calls no model and costs nothing. `scripts/council_debug_run.py` now prints it at the end of every council run. Tested offline only (`tests/test_rce_contribution_report.py`); not yet run on a live council.

## Changes from the Codex review of PR #9 (Dec 15, 2026)

1. **Launchpad routing (P1).** With `RCE_PROVIDER` set to `openrouter` or a council variant, the factory now returns a `ResearchPathRouter`. Launch Research requests go to the council (or the single OpenRouter model). Launchpad (context-aware enrichment) requests go to `RCE_LAUNCHPAD_PROVIDER`, which can be `openai` (default) or `mock`; any other value is rejected. No app-owned file was edited. Tests drive the real `research_universe_builder_page._provider_suggestions` and check the council is never called. Still open, and owned by the app: the Launchpad page does not surface `response.errors` when its provider fails.
2. **Cost limit (P1).** `max_cost_usd` is a **soft stop**, checked before each stage:
   - It stops when spend is already at the limit, or when any earlier call's cost is unknown.
   - It also stops when spend plus a projection would pass the limit. The projection is the most expensive call so far × the calls in the stage; the referee gets ×2.
   - Calls already running still finish, so a run can end above the limit by up to about one stage. The three parallel drafts are the main case.
   - Calls that error before returning are recorded as $0 (`no_response_assumed_zero`).
   - Every check is logged in `council_record.budget_checks`.
   - **The hard ceiling is the spending limit on the OpenRouter key.**
3. **Benchmark identity (P2).** The council's `model_name` now includes the council version, every seat's model ID, the referee model and the variant. `--resume` refuses a run label recorded with a different provider, model, prompt version or scoring config.
4. **Provider contracts (P2).** The capability-specific interfaces are documented in the contract (PR #10). Misspelled `RCE_PROVIDER` values still fall back to mock. That behavior predates the council and is left unchanged; a test now records it.

## Smoke test and v0.4 (Dec 15, 2026)

Smoke test, `ai-power-supply-chain`, council v0.3 with perspectives: $0.59, no errors.
- **First-draft overlap rose to 48%** (Dec 9: 42%; target ≤34%). GPT (revenue follower) and DeepSeek (skeptic) overlapped 56%, because both perspectives are strictness filters and converge on the same established names.
- **The critique round did not run.** The cost projection assumed each critique call would cost as much as the largest draft.
- The referee kept 66 companies. Score v0.2: 0.955, against 0.943 for GPT-5.4 alone ($0.20). Ticker errors: 4 of 66.

Cost calibration from the Dec 9 and Dec 15 live runs: a critique call costs 11–21% of the same researcher's first draft, a revision 16–35%, and the referee 46–49% of the largest draft. GPT-5.4 as a drafter cost $0.20, against $0.04 for gpt-5.4-mini.

v0.4 changes:
- **Cost projection** uses stage shares of the researchers' own draft costs: critique 0.25, revision 0.45, referee 0.60 × the largest draft.
- **Perspectives now differ by territory, not by strictness:**
  - Claude: supply-chain mapper (unchanged)
  - GPT: customer-side follower (buyers → suppliers with orders, backlog or contracts)
  - DeepSeek: international and mid-cap scout
- **The skeptic role moved into the critique round,** for every reviewer (`review_as_skeptic`).
- **The referee keeps at most 40 companies** (`max_final`). Extras are cut in tier order with a warning, and every optional pick needs a reason.

### v0.4 live run (Dec 15, 2026) and ticker fix

Live run, `ai-power-supply-chain`, $0.83: critique ran; first-draft overlap 26% (from 48%); final list 40; ticker errors 3 of 40; score v0.2 0.958 (GPT-5.4 alone: 0.943 at $0.20).

The fact-check removed 18 of DeepSeek's international names. Two causes:
- The perspective's wording made the model append the exchange to the ticker, e.g. `SU.PA (EURONEXT PARIS)`.
- The format rule rejected numeric home-market listings such as `6501.T` and `2308.TW`.

Fixed in the council only; the shared `TICKER_PATTERN` is unchanged. `_ticker` strips a trailing parenthetical, `COUNCIL_TICKER_PATTERN` accepts numeric listings with an exchange suffix, and the perspective now says to put the exchange in the rationale.

### GPT perspective revised (Dec 15, 2026)

In the v0.4 run, GPT's customer-side perspective named 28 companies no other researcher named, and 4 reached the final list. Most were the buyers themselves (utilities, power producers), because the wording said to "start from the buyers" and gave AI-infrastructure examples. A few were clear misfits (Warner Music Group, Pampa Energia). The revised wording:
- lists only the companies that sell to the buyers, not the buyers;
- uses no theme-specific examples, so it fits any question;
- requires named evidence (an order, contract, backlog or named customer) for every company.

Planned milestone question 3 (Kip, Dec 15): "Which publicly traded companies are positioned to help organizations find and fix weaknesses in cryptography already running in production, as AI makes those weaknesses faster and cheaper to discover and exploit? Exclude quantum-computing threats and post-quantum migration."
