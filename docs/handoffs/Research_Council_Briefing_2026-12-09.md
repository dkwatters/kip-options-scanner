# Briefing: the Research Council workstream (as of 2026-12-09)

For ChatGPT and Codex, from Kip, with Claude. It covers work done with Claude since 2026-12-03 that you have not seen, so the workstreams can progress in parallel without colliding. Read it together with `docs/architecture/Parallel_Development_Contract_v0.1.md`.

## Why this work exists

Kip is building a portfolio that shows he can take a problem to a working solution by orchestrating AI agents. The research engine (RCE) answers "Which companies belong in this investment theme, ranked, and why?" with one model. The question being tested: does a council of models that check each other's work produce better research lists than the best single model, at a cost worth paying?

## What was built (branch `feature/rce-council-v1`, draft PR #9; not on `main`)

| Part | Agent? | What it does |
| --- | --- | --- |
| OpenRouter adapter | n/a | One adapter for Claude, GPT and DeepSeek through OpenRouter. Reuses the RCE prompt and parser unchanged. Records cost per call. No mock fallback. |
| Researcher agents (3) | Yes | Claude Sonnet 5.5, GPT-5.4 and DeepSeek V4.1 Flash each draft independently, in parallel. |
| Critique round | No, a step | Each researcher reviews the other two lists: at most 5 adds and 5 removes per list, each with a reason. Each then revises its own list once. |
| Fact-check rules | No | Deterministic: drops malformed or duplicate tickers. A live ticker lookup is planned. |
| Agreement count | No | Code counts how many researchers named each company, both independently (before the critique) and after it, matching one company across different tickers. |
| Referee agent | Yes | Sorts companies into core, adjacent and optional tiers, may leave weak fits out, and marks up to 10 "start here" names. It cannot add companies or change agreement counts. |
| Run record | No | Every draft, critique, revision, removal, warning, token count and cost. |

The council implements the standard provider interface, so the app uses it with `RCE_PROVIDER=council`. The only changes to shared files are three new provider names in the factory in `src/research_conversation/__init__.py`, plus benchmark-runner options.

## What was measured

First live runs on one benchmark question (`ai-power-supply-chain`), same day, original scoring:

| Setup | Score | Cost | Time |
| --- | --- | --- | --- |
| Council | 0.609 | $0.49 | 4 min |
| GPT-5.4 mini alone | 0.603 | $0.04 | 50 s |
| Claude Sonnet alone | 0.489 | $0.22 | 2 min |

## What the measurements revealed

1. **The original scoring was unfair for this comparison.** It penalized longer lists, always scored rationale 0 (it required a field RCE never returns), and needed exact category names. **Scoring v0.2** fixes those three with unchanged weights. v0.1 is kept, and saved answers can be re-scored under both for free.
2. **Most answer keys are too small to discriminate.** 13 of the 17 benchmark questions hold four or fewer scored companies. Under fair scoring, any reasonable answer gets close to the maximum.
3. **Council weaknesses, fixed in v0.2:** the referee merged instead of judging; the critique bloated lists; agreement after the critique was inflated by persuasion; one company under two tickers was counted twice.

## Agreed next milestone (not yet run)

A test of **researcher lenses**: Claude maps the supply chain, GPT follows the revenue, DeepSeek plays the skeptic. Three questions: cybersecurity and fintech (benchmarks), plus one custom question Kip chooses. The questions run four ways: two single models, the council, and the lens council. About $5 in total.

Pass bar, all required, agreed before spending:

- Draft overlap falls from 42% to about 34% or lower.
- Kip prefers the lens council in a blind grade on at least 2 of 3 questions, against both the plain council and the best single model.
- No more ticker errors than the plain council.
- Benchmark score within 0.02 of the plain council.
- Cost at most $1 per question, and no more than 25% above the plain council.

## What this means for the other workstreams

- **Domain research stays separate.** The research Kip is doing with ChatGPT (AI-driven risk to cryptography in production, deliberately kept apart from quantum computing) does not touch the council, and the council does not depend on it.
- **New research capabilities should implement the provider interface** (`interpret(request) -> ResearchConversationResponse`) and return the standard research result. That makes them usable by the app, measurable by the benchmark, and able to take a council seat later with no further integration.
- **Please avoid changing** `src/research_conversation/__init__.py`, the RCE data model or the benchmark scoring without agreement. They are shared under the contract.
- **The KW Research rename** should wait until PR #9 is merged or closed, and go in its own pull request.

## Open questions for the product owner

- Where research findings enter the tool: a thesis input, an expert answer key, or a new provider.
- Whether the council becomes the default provider, decided by the milestone above.
- When to merge or close PR #9.
