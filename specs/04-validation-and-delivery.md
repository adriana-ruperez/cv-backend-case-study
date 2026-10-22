# Milestone 4: hosted validation and delivery

## 1. Requirements

- Inspect the configured hosted PostgreSQL database without changing it. Establish the actual schema, migration state, and relevant row counts before choosing migration commands. Never print or commit `backend/.env`, connection strings, keys, or CV contents.
- Apply only missing numbered migrations after a reviewed preflight; do not start the updated server against an old schema. Preserve existing rows and details. Keep destructive test setup on Docker only.
- Validate through the real API and services using the existing Alice and Bob development tokens. Import the four supplied CVs under Alice; use Bob only to verify cross-account GET/PUT/DELETE rejection. Do not add users or modify `AuthenticationService.LOCAL_USERS`. Keep `CAREER_MATCHING_JEV_ENABLED=false` and use the configured real OpenAI primary/fallback classifier.
- Cap the initial smoke run at **four actual OpenAI requests total**, including fallback attempts. Stop the run before a fifth request, report incomplete coverage, and clean up its own records. Record observed links, propagation, isolation, errors, and token usage; do not substitute mocked outcomes for live evidence.
- Preserve API/CLI contracts. Clean up only smoke-created CVs through normal `DELETE /cv/{id}` operations, even after a failure. Do not merge or deploy automatically.

## 2. Design of the solution

### Verified preparation state and schema gate

- Repository migrations are `001_initial.sql`, `002_add_career_details.sql`, and `003_shared_career_model.sql`. The repository has no migration ledger. Applied state must be inferred from PostgreSQL columns, constraints, and indexes, not from file presence.
- **Hosted state verified by a user-run read-only audit on 2026-10-22:** `cvs`, `cv_sections`, `cv_items`, `cv_attributes`, and `career_details` each have **0 rows**. `career_details.cv_item_id` exists; `cvs.person_id` and `cv_items.shared_employment_id` do not. `career_details.shared_employment_id`, all three shared-model constraints, and all four shared-model indexes are absent. `people` and `shared_employments` were absent from the audit's table/count output. This is the `001+002` schema pattern with `003_shared_career_model.sql` pending. No migration ledger exists in the repository, so file application history is inferred from schema signals rather than independently recorded. An earlier connection attempt in this execution environment failed at DNS resolution (`gaierror`) before SQL ran; the user-run audit supplies the actual state.
- This hosted schema does not satisfy the current models: startup `create_all()` cannot add the missing columns or change the career-details key. The current configuration has Jev disabled, matching primary `gpt-5.6-luna`, fallback `gpt-5.4-mini`, and a present OpenAI key; no key value was inspected or printed.
- Expected after `003`: `people`, `shared_employments`, `cvs.person_id`, `cv_items.shared_employment_id`, and `career_details.shared_employment_id`; the old `career_details.cv_item_id` is absent. Key checks: `fk_cvs_person_account`, `cv_items_shared_employment_id_fkey`, `career_details_shared_employment_id_fkey`, and indexes on account/person/shared links. If any subset is inconsistent, stop and investigate before applying SQL.
- Run this **read-only** audit from `backend/`; it prints only schema signals and aggregate counts:

  ```sh
  uv run python - <<'PY'
  import asyncio
  import asyncpg
  from src.utils.settings import env

  TABLES = ('cvs', 'cv_sections', 'cv_items', 'cv_attributes', 'career_details', 'people', 'shared_employments')

  async def main():
      url = env.DB_URL.replace('postgresql+asyncpg://', 'postgresql://', 1)
      conn = await asyncpg.connect(url, timeout=10)
      try:
          async with conn.transaction(readonly=True):
              rows = await conn.fetch('SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = ANY($1::text[])', TABLES)
              columns = {name: {r['column_name'] for r in rows if r['table_name'] == name} for name in TABLES}
              for name in TABLES:
                  if columns[name]:
                      print(f'{name}: count={await conn.fetchval(f"SELECT count(*) FROM {name}")}')
              for table, column in (('cvs', 'person_id'), ('cv_items', 'shared_employment_id'), ('career_details', 'cv_item_id'), ('career_details', 'shared_employment_id')):
                  print(f'{table}.{column}: {column in columns[table]}')
              names = await conn.fetch('SELECT conname FROM pg_constraint WHERE connamespace = current_schema()::regnamespace')
              required = {'fk_cvs_person_account', 'cv_items_shared_employment_id_fkey', 'career_details_shared_employment_id_fkey'}
              print('shared_constraints:', sorted(required & {r['conname'] for r in names}))
              indexes = await conn.fetch('SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()')
              required_indexes = {'ix_people_user_id', 'ix_cvs_person_id', 'ix_shared_employments_person_id', 'ix_cv_items_shared_employment_id'}
              print('shared_indexes:', sorted(required_indexes & {r['indexname'] for r in indexes}))
              ledgers = await conn.fetch("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() AND (table_name ILIKE '%migration%' OR table_name = 'alembic_version')")
              print('migration_ledgers:', [r['table_name'] for r in ledgers])
      finally:
          await conn.close()

  asyncio.run(main())
  PY
  ```

### Pending migration commands (prepared, not executed)

- The verified hosted schema has the `001+002` pattern and zero relevant rows, so **only `003_shared_career_model.sql` is pending**. If a repeated preflight shows a different state, stop and reassess; do not blindly replay any file. An empty schema would need `001`, `002`, and `003` in order, but that is not the hosted state observed here.
- Before any hosted migration, repeat the schema/count preflight; `003` aborts atomically if a detail belongs to a non-employment item (the current detail count is zero). Confirm a current database backup or recovery point outside this repository. The exact command for the verified `001+002` state is below, **prepared but not executed**. The file contains its own `BEGIN`/`COMMIT`:

  ```sh
  cd backend
  uv run python - <<'PY'
  import asyncio
  from pathlib import Path
  import asyncpg
  from src.utils.settings import env

  async def main():
      url = env.DB_URL.replace('postgresql+asyncpg://', 'postgresql://', 1)
      conn = await asyncpg.connect(url, timeout=10)
      try:
          old = await conn.fetchval("SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'career_details' AND column_name = 'cv_item_id')")
          new = await conn.fetchval("SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'cvs' AND column_name = 'person_id')")
          if not old or new or await conn.fetchval("SELECT to_regclass('people') IS NOT NULL"):
              raise RuntimeError('Schema is not the expected 001+002 baseline; stop')
          await conn.execute(Path('src/db/migrations/003_shared_career_model.sql').read_text())
          print('003_shared_career_model.sql applied')
      finally:
          await conn.close()

  asyncio.run(main())
  PY
  ```

- Re-run the read-only audit and assert pre/post counts of CVs, employment items, and career-detail rows match (all are currently zero), with every CV and employment item linked. Migration verification must precede API startup because `create_all()` creates missing tables but does not alter existing ones.

### Hosted smoke run

- Use a standalone smoke runner (not pytest, whose `conftest.py` replaces the OpenAI settings) with `CAREER_MATCHING_JEV_ENABLED=false` set before importing the app. Use an in-process `TestClient(app)` so the real routes, authentication dependency, service layer, PostgreSQL persistence, and OpenAI classifier run unchanged. Use `alice-token` for imports/edits and `bob-token` only for rejected cross-account detail operations. Do not modify the authentication mapping. Before app startup, perform a read-only schema check and record Alice's existing CV IDs; if Alice already has CVs, stop before writing because automatic matching could alter their identity links. Bob's pre-existing CVs are never modified. No PDF upload or Jev call is needed.
- The runner is `uv run cli.py validation smoke` from `backend/`, with `CAREER_MATCHING_JEV_ENABLED=false` in the process environment and no `TEST_DB_URL`/`TEST_MIGRATION_DB_URL`. It must be run only after migration verification and separate authorization for hosted writes. It prints a bounded JSON report without CV contents or credentials.
- Add a run-scoped OpenAI dispatch guard **before** each actual `responses.parse` request, including clients produced by `with_options`; permit at most four sends across the entire run. Matching sets SDK and service retries to zero, so each dispatch is one attempt. Capture response `usage` (input, output, cached input when available), model, and error category without logging prompts, keys, or CV contents. Raise a dedicated hard-stop signal before a fifth send so classifier fallback cannot silently exceed the budget; always run cleanup. Failed sends count even when token usage is unavailable. Record whether the configured primary or fallback handled each attempt. Do not change production matching decisions to fit the cap.
- Import `cv-en.json`, `cv-de.json`, `cv-en-varied.json`, and `cv-en-other-person.json` under Alice, stopping if the request guard is reached. Compare person and shared-employment IDs via read-only queries scoped to created CV IDs; compare with expected correspondence (first three share the same person/two underlying employments, varied extra role separate, fourth person separate). Record actual links and uncertain or incorrect outcomes rather than forcing expectations.
- PUT synthetic career details through one Alice employment item; GET the corresponding German/varied items and the other person's similar item to verify propagation and different-person isolation. Using Bob's token, assert that GET, PUT, and DELETE on the Alice item each return 404 and do not change its details. Duplicate an Alice CV and check fresh public IDs with shared details. Make one identity-relevant employment edit that should detach an entry, then restore it and reconcile through `CVService.reconcile_account('alice')`; record actual links/details after each step.
- In `finally`, delete exactly the Alice CV IDs returned by successful smoke imports/duplication, in reverse creation order, through `DELETE /cv/{id}` with Alice's token. Verify Alice's CV IDs equal the pre-run snapshot and report any failed deletion for manual follow-up. Do not delete Bob's records or use SQL `DELETE`, `TRUNCATE`, table recreation, or schema drops for hosted cleanup.

## 3. Acceptance criteria

1. Hosted preflight reports real counts and confirms one coherent schema state; any needed migration preserves CV, employment-item, and detail counts/values and passes its linkage checks.
2. The four Alice API imports record actual person/employment groups, including translations, varied wording, additional role, and different person. Shared detail PUT/GET, duplication, relevant edit, reconciliation, and Bob's GET/PUT/DELETE rejection are observed through real services; discrepancies are reported.
3. Jev remains disabled. The whole initial smoke run sends at most four OpenAI requests including fallbacks. Reaching the cap stops further validation and is reported as incomplete, with no fifth request.
4. Only smoke-created Alice CVs are deleted by application operations. Alice's pre-run CV IDs and all Bob records are preserved. Existing API/CLI formats are preserved. The report includes per-attempt model, outcome, token usage or unavailability, observed links, failures, cleanup result, and limitations.

## 4. Validation

- Keep all pytest migration/integration tests on the Docker `db-test` database. `tests/conftest.py` accepts `TEST_DB_URL` only for a local host and database name ending `_test`; `TEST_MIGRATION_DB_URL` is similarly guarded. The migration test creates and drops a temporary schema and deliberately inserts/deletes rows there. Other integration tests create/delete CVs; no test truncates or drops the public application tables. `TestClient` startup calls `SQLModel.metadata.create_all()`, and the Docker `db-test` data directory is temporary. Therefore **never** set either test URL to the hosted database or run these tests against it.
- After completing and recording hosted validation, follow the agreed workflow: use `feature/4-validation-and-delivery` from updated `main` after milestone 3 is merged; commit the final report and any necessary fixes, push, and open a PR against `main` with checks and limitations. Do not merge automatically.
- Repeat focused Docker tests, Pyright, and Ruff before delivery. For hosted validation, first run only the read-only audit, review the selected migration, then run the bounded smoke harness as a separate, explicitly authorized step. No hosted migration or smoke mutation is performed during spec preparation.

## 5. Trade-offs and known limitations

- The hosted database cannot currently be reached from this execution environment because DNS resolution fails. Its schema and counts were supplied by a user-run read-only audit. Post-migration and live smoke results remain unverified.
- Four requests may be insufficient for all semantic comparisons across four CVs, especially with fallback or reconciliation. Stop at the cap and report which checks were completed; a later budget decision is separate.
- The development authentication layer has only Alice and Bob. The smoke runner refuses to import if Alice already has CVs, because matching new fixtures against them could alter their identity links. Live classifier availability, token usage, and match quality are unknown before the hosted run.
