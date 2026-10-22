# Milestone 3: optional Jev employment decisions

## 1. Requirements

- Add an optional Jev decision stage, disabled by default with `CAREER_MATCHING_JEV_ENABLED=false`. Disabled mode keeps the milestone 2 deterministic → OpenAI path exactly: no Jev client initialization, credential requirement, or request.
- Enabled mode uses deterministic gates → Jev → the existing OpenAI primary/fallback classifier when Jev fails, is unusable, or is uncertain. A supported Jev `different` decision is final; do not call OpenAI to seek a different answer.
- Keep person matching, clear-period and exact-text rules, candidate ambiguity, detail-conflict preservation, transaction/ownership checks, API/CLI contracts, and PostgreSQL state unchanged. Keep OpenAI model settings and PDF extraction behavior unchanged.
- Require `TYPESAFE_API_KEY` only when enabled. A missing or blank enabled key must fail application/CLI startup with a clear configuration error that does not reveal secrets; startup does not check whether the key is valid. Provider authentication failures at request time fall back to OpenAI.
- Implement an executable integration. Do not add placeholder or commented-out calls. Do not make paid Jev calls during this milestone: the account has no funding.

## 2. Design of the solution

### Documented TypeSafe contract

The [TypeSafe introduction](https://docs.typesafe.ai/introduction) describes one `state` and multiple independent typed `questions` in one request. [Noul](https://docs.typesafe.ai/primitives/noul) is the suitable yes/no primitive: its `noul` answer is the probability of **yes** in `[0,1]` and has **no separate `confidence` field**. In contrast, [Choice/Score confidence](https://docs.typesafe.ai/confidence) summarizes their probability distribution; it is not the probability of the selected answer. Do not treat Noul probability as a separate confidence score.

Use the documented HTTP endpoint `POST https://api.typesafe.ai/v1/systemone` with `Authorization: Bearer <key>` and JSON `model`, `state`, and `questions`. Each question uses `type: "noul"` and `instructions`; successful responses contain `model` and named `answers` with `type: "noul"` and `noul`. The Python SDK is not installed, and installing it was blocked by DNS, so use the project's existing `httpx` dependency as a direct runtime dependency. This is a transport-only adjustment; the question and response shapes come from the [API schema](https://api.typesafe.ai/openapi.json). The documented alias `jev-latest` is the provisional default for `CAREER_MATCHING_JEV_MODEL`; it can move, so record the versioned response `model` when available and allow a configured versioned ID. Do not assume account access or live compatibility from documentation. See the [models reference](https://docs.typesafe.ai/models).

Send one bounded, structured `state` containing only the two entries' employer, title, dates at supplied precision, city, and short description, reusing milestone 2 field limits. Exclude names, contacts, account/CV/item IDs, and private career details. Ask five independent Nouls in one `system_one` request: `same_employer`, `same_underlying_role`, `compatible_period`, `distinct_role_or_promotion_evidence`, and `separate_period_or_rehire_evidence`. The final two ask for affirmative evidence beyond wording/title differences and small month differences alone. Instructions state general criteria, including translations, employer evidence, partial dates, and the supporting status of city/description; they contain no fixture-specific terms, dictionaries, or verdicts. Question keys are local request/response identifiers, not model IDs.

### Decision and orchestration

Validate that all five named answers are Nouls with finite values in `[0,1]`; missing, malformed, or internally contradictory answers are `uncertain`. Provisional configurable thresholds: `CAREER_MATCHING_JEV_YES_MIN=0.95` and `CAREER_MATCHING_JEV_NO_MAX=0.05`, validated so `0 <= NO_MAX < YES_MIN <= 1`. These are **probability** thresholds, not confidence thresholds.

- `same`: all three equivalence probabilities meet `YES_MIN`, both distinctness probabilities are at most `NO_MAX`, both employers and titles are nonempty, and each entry supplies at least one start or end year. Existing deterministic contradictions still veto `same`.
- `different`: `same_employer <= NO_MAX` with both employers nonempty; or `same_underlying_role <= NO_MAX` together with `distinct_role_or_promotion_evidence >= YES_MIN` and a nonempty title or description in both entries; or `compatible_period <= NO_MAX` together with `separate_period_or_rehire_evidence >= YES_MIN` and at least one start or end year in both entries. If a distinctness probability and its corresponding equivalence probability both meet `YES_MIN`, the pair is contradictory and therefore `uncertain`. A mere title, description, or city difference cannot satisfy a negative gate alone.
- Otherwise `uncertain`; invoke the existing OpenAI classifier. If OpenAI also fails, milestone 2's conservative behavior leaves the entries separate. Never convert Jev uncertainty into a match, and never use OpenAI to overturn a supported Jev negative.

Keep milestone 2's `EmploymentClassifier.classify` as the single orchestration point and preserve its `same | different | uncertain` result contract. Extract only the existing OpenAI call path into a private method; add a small Jev adapter under the matching feature with the same decision result type. Avoid a general provider framework or duplicated person, employment, conflict, or persistence rules. Run deterministic separation/exact match before constructing a Jev HTTP client. Read the enable flag at startup and create the adapter only when enabled. Validate only key presence in settings at startup. Each Jev request owns an `httpx.AsyncClient` under `async with`, which closes it on success, error, or cancellation in both API and CLI lifecycles; no process-global Jev client survives application shutdown or CLI exit. Disabled tests must work without `TYPESAFE_API_KEY` and without Jev network access.

Allow **one Jev HTTP request per employment pair**, containing all five questions, with no automatic retries and a 2-second wall-clock budget. If fallback is needed, retain the existing 20-second total OpenAI budget and its at-most-two attempts; the combined **per employment pair**, not per import or reconciliation, budget is at most 22 seconds and three provider requests. Handle transport/timeout, non-2xx HTTP (including 401, 422, 429, and 529), and malformed-response failures; log only provider/error category and request ID if available, never state or credentials. Every Jev runtime failure, including invalid credentials, falls back to OpenAI; only missing enabled credentials fail startup. The [HTTP error reference](https://docs.typesafe.ai/api/errors) documents these status codes.

## 3. Acceptance criteria

1. With the flag absent/false, an application start, import, edit, and reconciliation use the exact milestone 2 deterministic → OpenAI path; no key, Jev client, or Jev request is needed. PDF extraction and OpenAI settings remain unchanged.
2. With the flag true and a missing or blank key, startup fails clearly; key validity is checked by TypeSafe during requests. With a nonempty key, one bounded Jev request evaluates the five documented Noul questions for each non-deterministic pair; deterministic matches/rejections do not call Jev.
3. Supported Jev `same` and `different` outcomes obey the probability gates. A supported negative does not call OpenAI. Uncertain, contradictory, missing/malformed, timed-out, or failed Jev results invoke the existing OpenAI path once, preserving its primary/fallback limits and conservative failure behavior.
4. All person, employment, ambiguity, privacy, detail-conflict, edit/reconciliation, account isolation, API/CLI, and PostgreSQL behaviors from milestones 1–2 remain valid. No personal identifier or private career detail reaches Jev.

## 4. Validation

- Unit tests use `httpx.MockTransport` and mock the OpenAI service. Cover disabled startup and workflows with no Jev key/network/client; enabled missing-key startup error; one-request/five-question shape and bounded state; deterministic short-circuit; positive, supported negative, and uncertainty decisions; conflicting, missing, out-of-range, NaN, and wrong-type answers; timeout, transport, 401/422, 429/529, and response-validation errors; OpenAI fallback and per-pair request/time bounds. Assert client closure on success and error, no OpenAI call after a supported Jev negative, and no PDF extraction configuration change.
- Reuse the disposable Docker `db-test` PostgreSQL suite from [milestone 2](02-career-matching.md) for import/edit/reconciliation, shared details, conflicts, and account isolation in both disabled mode and selected enabled-mode tests with Jev mocked. Run Pyright and Ruff. Do not call the hosted database or live Jev API.
- Reproduce the focused checks from the repository root:

  ```sh
  export TEST_DB_PORT=55433
  docker compose --profile test up -d --wait db-test
  cd backend
  export TEST_DB_URL="postgresql+asyncpg://case_study_test@127.0.0.1:${TEST_DB_PORT}/case_study_test"
  export TEST_MIGRATION_DB_URL="$TEST_DB_URL"
  export OPENAI_API_KEY=test-key
  uv run pytest tests/test_jev_decisions.py tests/test_career_matching.py tests/test_career_matching_integration.py tests/test_shared_career_model.py tests/test_cv_api.py tests/test_cv_clone.py tests/test_cv_conversion.py -q --tb=short
  uv run pyright
  uv run ruff check src tests _cli
  cd ..
  docker compose --profile test stop db-test
  ```
- Record Jev as **implemented but disabled**. Live API compatibility, account/model access, calibration, multilingual matching quality, and both threshold values remain unverified until funding permits a separate opt-in evaluation. Mocked tests prove integration and routing, not model accuracy.

## 5. Trade-offs and known limitations

- Five atomic Nouls fit one request and expose decision evidence, but the fixed probability gates are conservative and uncalibrated for this domain. A later measured evaluation may change thresholds or pin a versioned model; `jev-latest` can move.
- Jev adds up to two seconds to a non-deterministic pair when enabled, then the unchanged OpenAI budget on fallback. Missing evidence and ambiguous outputs deliberately remain uncertain, which can leave valid identities separate.
- The external TypeSafe API and multilingual behavior cannot be verified without funded access. Disabled-by-default operation preserves the validated milestone 2 path while the integration is reviewed.
