# Research Council: technical handoff (as of 2026-12-09)

**From:** Claude, with Kip (product owner)
**To:** ChatGPT and Codex
**Purpose:** give you the full context on the work Kip and Claude did from 2026-12-02 to 2026-12-09, so all three contributors plan from the same facts. Read it with `docs/architecture/Parallel_Development_Contract_v0.1.md`. A reply template is in section 11.

## 1. Where the work lives

| Item | State |
| --- | --- |
| Repository | `dkwatters/kip-options-scanner` (planned rename: KW Research, not yet done) |
| `main` | a876f91, 2026-12-03, the UI workflow merge (PR #8). Unchanged since. |
| Council branch | `feature/rce-council-v1`, 8 commits, **pushed but not merged** |
| PR #9 | Draft, open. Research Council v0.1 → v0.3 plus scoring v0.2. 19 files, about 2,900 lines added, 16 removed. |
| PR #10 | Open, docs only. The parallel-development contract and this handoff. Intended to merge to `main` before new research capabilities are built. |
| Tests | 630 pass. 2 fail in `tests/test_research_universe_streamlit.py` (manual-add flows). They fail identically on `main` and on PR #8, and predate this work. |

"Not committed" in conversation means **not merged to `main`**. The council work is committed and pushed to its own branch, and is reviewable in PR #9.

## 2. The problem and the hypothesis

The research engine (RCE) answers one question type: *"Which public companies belong in this investment theme, ranked, and why?"* It returns a proposed research universe. Before this work, one model answered (OpenAI gpt-4.1-mini).

**Hypothesis:** several models from different vendors, which draft independently, critique each other, revise once and are judged by a separate referee, produce better research lists than the best single model, at a cost worth paying.

**Kip's portfolio goal:** show that a product manager without a coding background can take a problem to a working, measured solution by orchestrating AI agents (Claude, ChatGPT/Codex, and agents inside the product).

## 3. What was built

### 3.1 Architecture

```text
Research question
      │
      ▼
Researcher agents (parallel, via OpenRouter)      ← v0.3: each has a lens
  Claude Sonnet 5.5 │ GPT-5.4 │ DeepSeek V4.1 Flash
      │
      ▼
Critique round (step, not an agent): each reviews the other two lists
  at most 5 adds and 5 removes per list, each with a reason
      │
      ▼
Revision (step): each researcher fixes its own list once
  skipped if the critiques suggest nothing
      │
      ▼
Fact-check rules (code, not AI): malformed, missing or duplicate tickers removed
      │
      ▼
Agreement counts (code): how many researchers named each company,
  independently (drafts) and after the critique, matched across tickers by company name
      │
      ▼
Referee agent: core / adjacent / optional tiers, may leave weak fits out,
  at most 10 "start here"; cannot add companies or change agreement counts
      │
      ▼
Standard RCE research result + full run record (every call, token count and cost)
```

### 3.2 Agents compared with deterministic parts

| Part | Agent? | Why |
| --- | --- | --- |
| Researchers (3) | Yes | Judgment: which companies belong, and why |
| Critique, revision | Steps performed by the researchers | Peer review, bounded to one round so runs always finish |
| Fact-check | No, rules | Must be exactly right and repeatable |
| Agreement counting | No, code | The referee must not be able to inflate consensus |
| Referee | Yes | Judgment: rank, tier and cut |
| Run record | No | Audit trail |

This follows the repo's existing principles: "RCE translates intent, not outcomes" and "AI never establishes truth".

### 3.3 Files (PR #9)

| File | Role |
| --- | --- |
| `src/research_conversation/openrouter_provider.py` | One adapter for any OpenRouter model. Reuses the existing RCE system prompt, user prompt and parser unchanged, so results are comparable. Records tokens and cost per call (OpenRouter's reported cost, else a list-price estimate). JSON mode with a single retry without it. 32,000-token output limit (reasoning models need the headroom). Optional `lens`. **No mock fallback.** |
| `src/rce_council.py` | Council orchestration (v0.3). Implements the provider interface. Prompts for the critic, reviser and referee. Guardrails, cost cap, progress lines, `draft_overlap`, `count_agreement` / `company_key` (one company across tickers). |
| `src/rce_ticker_check.py` | Read-only Tradier lookup: ok, name mismatch, not found, non-US format. |
| `src/rce_benchmark_metrics.py` | Scoring v0.2 path, selected by config; the v0.1 path is unchanged. |
| `src/rce_benchmark_runner.py` | New providers (`openrouter`, `council`, `council-no-critique`, `council-lenses`), a marker check per provider, provider-reported cost, real errors on failure, scoring config option. |
| `src/research_conversation/__init__.py` (**shared**) | Factory only: the same provider names available to the app through `RCE_PROVIDER`. No data-model change. |
| `config/rce_benchmark_scoring_v0.2.json` | New rubric version. Weights and penalties identical to v0.1. |
| `scripts/council_debug_run.py` | Runs one question through the council, or one model with `--single`, prints every stage and saves the full record. |
| `scripts/run_rce_benchmarks.py` | New provider choices, cost per run, `--scoring-config` (default v0.2). |
| `scripts/rescore_rce_artifacts.py` | Re-scores saved answers under v0.1 and v0.2 with no model calls. |
| `scripts/check_research_tickers.py` | Ticker error counts for saved answers. |
| `scripts/blind_grade.py` | Blind A/B grading sheet, a separate answer key, tally. |
| `scripts/forward_log.py` | Forward-only performance log against a theme ETF (1, 3 and 6 months). |
| `tests/test_rce_council.py`, `tests/test_rce_lens_milestone.py`, `tests/test_rce_benchmark_scoring_v0_2.py` | 41 offline tests using a scripted fake OpenRouter client. No network, no cost. |
| `docs/research/POE-B007_RCE_Council_v0.1.md` | Release record in the repo's POE format: decisions, rejected alternatives, evidence, limits. |

### 3.4 Data contract (unchanged core, additive fields only)

The council returns the standard `ResearchConversationResponse` (`rce-response-schema-v0.1`). Each candidate keeps the existing fields (`ticker`, `company_name`, `inclusion_rationale`, `subdomain`/`category`, `confidence`). The council **adds** optional fields only:

```json
{
  "ticker": "ETN",
  "company_name": "Eaton Corporation",
  "inclusion_rationale": "Switchgear, UPS and power distribution for data centers.",
  "subdomain": "Electrical equipment and power distribution",
  "confidence": 0.95,
  "council_tier": "core",
  "start_here": true,
  "council_rank": 1,
  "agreement_label": "3 of 3",
  "agreed_by": ["claude", "deepseek", "gpt"],
  "independent_agreement_label": "2 of 3",
  "independent_agreed_by": ["claude", "deepseek"]
}
```

The artifact also gains a `council` section (members, lenses, agreement, draft overlap, tier counts, start-here list, unresolved disagreements, referee summary, warnings, total cost), and `raw_response.council_record` holds the full stage-by-stage record.

### 3.5 How to use it

| Where | How |
| --- | --- |
| App | `.env`: `RCE_PROVIDER=council` (or `council-lenses`, `council-no-critique`, `openrouter` with `RCE_OPENROUTER_MODEL`) and `OPENROUTER_API_KEY` |
| Benchmark | `python scripts/run_rce_benchmarks.py --benchmark <id> --provider council --persist` |
| Any question | `python scripts/council_debug_run.py --question "..." [--lenses]` or `--single openai/gpt-5.4` |

## 4. Timeline and decisions

| Date | Event | Decision and reason |
| --- | --- | --- |
| 12-02 | Kip framed the portfolio goal: problem to solution, with agent architecture | Build on the existing RCE provider interface rather than a new system |
| 12-03 | Council v0.1 built offline: 19 tests, PR #9 draft | Plugs in as an ordinary RCE provider so the app needs no changes. OpenRouter chosen for one key and one bill. Mid-tier model per vendor for fairness. |
| 12-03 | Kip set the budget rule | No paid runs without an agreed purpose and pass bar; clear low-hanging fixes first |
| 12-09 | First live run failed: GPT's output cut off, DeepSeek empty, at the 8,000-token cap | Limit raised to 32,000; cut-off answers named as such; failed calls still count toward cost |
| 12-09 | First complete live run: 3 drafts, critique, revision, referee; 53 companies; $0.47 | Exposed four weaknesses (section 5) |
| 12-09 | Council v0.2 | Referee tiers and start-here cap; critique capped at 5+5 with reasons; independent agreement; one company across tickers counted once |
| 12-09 | First scored comparison (section 6) | The scoring itself was flawed, so scoring v0.2 was built and the full paid comparison paused |
| 12-09 | GPT seat moved from GPT-5.4 mini to GPT-5.4 | Closer tier match to Claude Sonnet 5.5 |
| 12-09 | Council v0.3: researcher lenses, plus measurement tools | Councils only beat single models when members make different errors; the tools test this before spending |
| 12-09 | Parallel-development contract (PR #10) | Codex is about to add research capabilities; this prevents collisions |

**Rejected alternatives:** open-ended multi-round debate (cost and non-termination); agents rewriting their own prompts; separate repositories per workstream (makes the later merge harder); a deterministic merge when the referee fails (a run fails visibly instead); mock fallback in any council path.

## 5. What the first live run revealed about the council

From the full record of the first complete run (`ai-power-supply-chain`):

1. **The referee merged instead of judging.** It kept 53 of about 55 companies. Fixed in v0.2 with tiers and a cut.
2. **The critique bloated the lists.** One reviewer suggested 21 additions to a single list. Fixed in v0.2 with a cap of 5+5, each with a reason.
3. **Agreement after the critique was persuasion.** Siemens was named independently by one researcher and showed as "3 of 3" after the critique. Fixed in v0.2: independent agreement is recorded too.
4. **One company under two tickers was counted as two companies.** ABB as ABB/ABBNY, Schneider as SBGSY/SU.PA. Fixed in v0.2 with matching by company name.
5. **Draft overlap was 42% on average.** The three researchers largely repeated each other, which motivated the v0.3 lenses.
6. **Cost:** Claude's first draft was $0.20 of the $0.47 total. Drafts took 110–123 seconds; a full council run takes about 4 minutes.

## 6. Measurements and what they mean

Same question, same day, scoring v0.1:

| Setup | Score | Cost | Time |
| --- | --- | --- | --- |
| Council v0.2 | 0.609 | $0.49 | 244 s |
| Council v0.1 | 0.608 | $0.52 | 266 s |
| GPT-5.4 mini alone | 0.603 | $0.04 | 50 s |
| Claude Sonnet 5.5 alone | 0.489 | $0.22 | 115 s |
| gpt-4.1-mini (Jul 13 baseline, older answer key) | 0.579 | about $0.01 | 34 s |

**These scores are not a valid comparison**, because scoring v0.1 has three defects:

- **Validity** credits only answer-key companies but divides by every company returned, so longer lists lose. A 53-company list scored 0.06.
- **Rationale** requires a `role_summary` field that RCE never returns, so it is always 0.
- **Categories** require an exact name match, so the council scored 0 on 20% of the weight.

**Scoring v0.2** fixes these three with weights unchanged. The same council answer scores 0.614 under v0.1 and 0.958 under v0.2.

**The deeper limit:** 13 of the 17 benchmark answer keys hold four or fewer scored companies, usually the obvious leaders. Under fair scoring, any reasonable answer is close to the maximum, so the benchmark cannot tell a good list from a great one. It remains useful as a floor and regression check, not as a judge of the council.

**What the benchmark is, in investor terms:** a test of research coverage (are the right companies named), with no prices, returns or time window. A council answer cannot be backtested honestly, because the models were trained on data that includes later outcomes. Only forward tests are valid; `forward_log.py` starts that record.

## 7. The agreed next milestone (not run; about $5)

Questions: `critical-infrastructure-cybersecurity`, `fintech`, and one custom question from Kip (AI-driven risk to cryptography already in production, framed apart from quantum computing). Each runs four ways: GPT-5.4 alone, Claude Sonnet 5.5 alone, the council, and the lens council. All runs are saved.

Lens assignments: Claude is the supply-chain mapper, GPT the revenue follower, DeepSeek the skeptic.

Pass bar, all required:

1. Average draft overlap at or below about 34% (from 42%).
2. Kip's blind grade: the lens council preferred on at least 2 of 3 questions against the plain council, and no worse than the best single model on at least 2 of 3. Kip marks each of the top 10 as "belongs, right reason", "belongs, wrong reason" or "doesn't belong", lists up to 3 missing companies, and picks a list.
3. Ticker errors (Tradier check) no higher than the plain council.
4. Benchmark score (v0.2) within 0.02 of the plain council.
5. At most $1 per question, and no more than 25% above the plain council.
6. All offline tests pass.

Plan: Codex reviews PR #9 (read-only) before this money is spent.

## 8. Known limits

- The fact-check in the council is format-only; the Tradier existence check exists as a tool but is not yet wired into the council.
- No council screen in the UI yet. The council's ranked list flows through the existing RCE screens; tiers, agreement and the run record are in the data, not displayed.
- The referee defaults to Claude, which also holds a researcher seat. Possible bias, configurable, not yet measured.
- The tool takes only a question. It cannot take a user thesis (for example, "weight crypto-agility over hardware") as input. This is a likely next feature for expert users.

## 9. Integration points for your workstreams

- **New research capabilities should implement `ResearchConversationProvider.interpret(request) -> ResearchConversationResponse`.** They are then usable by the app, scored by the benchmark and the new tools, and able to take a council seat later without further integration.
- **Domain research enters through an agreed door:** a thesis input, an expert answer key (a benchmark fixture), or a new provider. It does not edit council or RCE logic.
- **Shared files** (`src/research_conversation/__init__.py`, `openai_provider.py`, `requirements.txt`, CI workflows) change only by agreement.
- **The KW Research rename** waits until PR #9 is merged or closed, in its own PR.

## 10. Glossary

| Term | Meaning |
| --- | --- |
| RCE | Research Conversation Engine: turns a research question into a proposed research universe |
| Provider | An implementation of the RCE interface (OpenAI, mock, OpenRouter, council) |
| Research universe | The proposed list of companies for a theme |
| Lens | A fixed instruction that gives a researcher a distinct angle |
| Independent agreement | How many researchers named a company before seeing each other's lists |
| Draft overlap | Shared companies divided by all companies named, per pair of researchers |
| Start here | The referee's shortlist (at most 10) of the best first names to research |
| POE record | The repo's release-evidence document format (`docs/research/POE-B00x`) |

## 11. Reply template, for ChatGPT's equivalent handoff

Kip has asked for the same level of detail on the research work done in ChatGPT. To make it easy to line the two up, please cover:

1. **The question:** exact wording, scope, and what is deliberately excluded (for example, quantum computing).
2. **Findings:** conclusions, each with its sources and your confidence.
3. **Reasoning and decision tree:** how a finding leads to a conclusion about a company or a theme, step by step.
4. **Companies:** any company lists produced, with ticker, role and rationale, in the research-result format of section 3.4 if possible.
5. **What is uncommitted:** what exists only in conversation, and what is meant to become code.
6. **Planned code (Codex):** modules, data it will produce or need, and which files it expects to touch.
7. **Proposed integration door:** thesis input, answer key, new provider, or something else, and why.
8. **Conflicts:** anything in this handoff or the contract that would block or complicate your plan.
