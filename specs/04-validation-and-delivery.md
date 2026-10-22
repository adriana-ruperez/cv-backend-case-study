# Milestone 4: validation and delivery

## 1. Requirements

- Preserve API/CLI contracts, PostgreSQL persistence, account isolation, private-detail ownership, and all existing hosted demonstration data.
- Record verified automated behavior separately from user-reported hosted observations. Do not infer model quality or request-level costs from HTTP success logs.
- Keep Jev disabled by default and make no further paid inference calls during delivery.
- Remove one-time investigation instrumentation and keep a reproducible disposable PostgreSQL test workflow.

## 2. Design and rationale

- The schema stores account-scoped people, person-owned shared employments, CV employment links, and one private-detail row per shared employment. Migration 003 backfills old rows without guessing which CVs match.
- Person candidates come only from the current account and require direct evidence from an individual CV: compatible names with matching email or phone, or both contacts when a complete name is unavailable. Known birth-date conflicts and ambiguity prevent a new automatic person match.
- Employment matching applies deterministic period separation and exact evidence first. Remaining candidates use bounded semantic decisions across every CV entry linked to a candidate shared employment. A group is accepted only with at least one supported `same`, no `different`, and no second supported group. Up to six aliases are classified per OpenAI batch; larger groups are split without dropping evidence. Uncertain or malformed output leaves unresolved links separate.
- Conflicting private details remain on their original shared employments instead of being silently overwritten. CV and shared-employment locks, account revision checks, and transactional orphan cleanup guard concurrent link changes and detail writes. The OpenAI primary and fallback are bounded to two generation attempts per batch, without stacked SDK/service retries. Explicit `uncertain` does not trigger fallback; unusable output or eligible failures can. Jev remains optional and disabled.
- Trade-offs: conservative matching can leave valid duplicates separate; semantic classifications incur latency and cost; provider verdicts are not ground truth. Batching reduces redundant per-alias requests in the code, but no measured cost reduction is claimed from hosted logs.

## 3. Acceptance criteria

1. Migration 003 upgrades an existing 001+002 schema without losing prior rows or details; fresh Docker databases apply 001, 002, and 003 in order.
2. Independently imported versions of one person's employment can share details, while another person's entries remain separate. Duplication, relevant edits, reconciliation, conflict preservation, ownership checks, and deletion behave as covered by the automated suite.
3. API routes and payloads and existing CV/career-detail CLI commands remain unchanged; `cv reconcile` is available. Jev remains disabled by default and needs no TypeSafe key in that mode.
4. Delivery includes the README, this record, passing local static checks, and the full disposable PostgreSQL suite. Hosted demonstration records are retained.

## 4. Validation notes

### Manual hosted observations

The following outcomes were reported from the hosted demonstration, not re-run by this agent during finalization:

- Migration `003_shared_career_model.sql` succeeded on an empty database. It therefore demonstrated schema upgrade but did not exercise preservation of pre-existing hosted details; that is covered by a Docker migration test.
- Alice now has **5 CVs**, **2 referenced people**, and **5 referenced shared employments**. Maya's English, German, and varied CV versions share the corresponding employments; Mia remains a separate person.
- The Manager detail row is stored once and shared: **65,000 EUR**, **40 weekly hours**, and **5 direct reports**. Updating it through the German CV propagated immediately to the English CV.
- After batching, a repeated varied import produced **7 successful OpenAI HTTP requests** and preserved the expected identity counts and shared Manager details. The logs do not establish the model/verdict for each request, a measured cost reduction, or a verified explanation of all seven requests.
- Manual hosted checks for Bob's cross-account access, identity-relevant edits, private-detail conflicts, and deletion were **not reported as completed**. The earlier four-request hosted smoke plan was not completed as a bounded end-to-end run. Hosted demonstration rows are intentionally retained.

### Automated coverage

- Mocked unit tests cover deterministic person rules, employment date and exact gates, per-alias batching, contradictory verdicts, fallback behavior, and disabled/enabled Jev routing. Jev tests make no paid calls; live TypeSafe API compatibility, threshold calibration, and matching quality remain unverified.
- **Automated result:** the user ran the complete suite against Docker `db-test` with command-scoped test URLs and synthetic OpenAI settings on 2026-10-22: **47 passed in 2.59 seconds**, including migration and integration tests; none were skipped. This covers migration preservation and constraints, API ownership, shared-detail propagation, duplication, edits, reconciliation, and conflict preservation. The agent ran `uv run pyright` from `backend/` (**0 errors, 0 warnings**) and Ruff on `src tests _cli` (**all checks passed**). The exact disposable-database command is in [README](../README.md#automated-validation). No test targeted the hosted database.
- The one-time hosted smoke CLI was removed after Alice acquired persistent demonstration CVs: its preflight deliberately rejected any pre-existing Alice CV and its cleanup would remove its own fixtures. No hosted data was removed during finalization.

## 5. Trade-offs and remaining limitations

- The live OpenAI classifier produced successful responses during manual hosted use, but its complete request-level decisions and token usage were not captured here. Semantic quality, cost, and why precisely seven POSTs occurred remain open.
- Jev is implemented behind `CAREER_MATCHING_JEV_ENABLED=false` with mocked coverage only. A funded, separate live evaluation is needed before enabling it.
- The schema has no migration ledger; operators must inspect the current schema before applying numbered SQL. Migration 003 is already applied to the hosted demonstration and must not be replayed there.
