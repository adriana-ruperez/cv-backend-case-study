# Current state: career details across CVs

## Repository areas

- `backend/src/cv/`: CV API, persistence models, API contracts, conversion between API data and SQLModel rows, and synchronization of edited CVs.
- `backend/src/cv/_extraction/` and `_conversion/`: PDF extraction and conversion to/from persisted CV data. `backend/src/cv/_sync/` applies edits to existing rows.
- `backend/src/career_details/`: private employment-detail API, service, contract, and model.
- `backend/src/db/`: async SQLAlchemy setup, model registration, session wrapper, and numbered SQL migrations.
- `backend/_cli/`: CLI commands for CV import/list/duplication and career-detail show/set.
- `backend/examples/`: four synthetic CV JSON fixtures; `backend/tests/`: conversion, cloning, and API workflow tests.

## Existing flows

- Structured import: `CVService.import_cv` calls `_clone_cv_data_with_new_ids`, converts the fresh-ID data via `CVDatabaseConversionService`, and saves it. PDF import extracts data first, then follows conversion/persistence. CLI import uses the same service (`backend/_cli/cv/import_cv.py`).
- Duplication: `CVService.duplicate_cv` loads an account-owned CV, deep-copies its data with new CV/section/item IDs, records `parent_cv_id`, and persists it. Career details are not copied because the clone contains CV content only.
- Edit: `PUT /cv/{cv_id}` validates IDs in `CVService._convert_update_request_to_cv_data`; existing IDs are retained, missing IDs are generated. `CVDatabaseSyncService.sync_to_database` updates, adds, and removes sections/items. Removed employment items cascade-delete their details.
- Career details: `CareerDetailsService` verifies that the supplied item is an employment item owned by the authenticated account, then reads/upserts/deletes one row keyed by that item ID. The router keeps the existing GET/PUT/DELETE `/career-details/{cv_item_id}` contracts; CLI show/set delegates to the same service.
- No import, edit, or duplicate path identifies a person or a real-world employment shared by multiple CV entries. The database key currently makes every entry independent.

## Database model (code and migration definitions)

`backend/src/db/migrations/001_initial.sql` defines:

- `cvs`: CV and person-profile fields, `user_id`, optional `parent_cv_id` self-reference (`ON DELETE SET NULL`); indexed `user_id`; target-country format check.
- `cv_sections`: belongs to a CV (`ON DELETE CASCADE`), typed and ordered; deferred unique `(cv_id, position)` and a partial unique index allowing one standard section of each type per CV.
- `cv_items`: generic content rows, including employment title/organization/date/description; belongs to a section (`ON DELETE CASCADE`), indexed `section_id`; deferred unique `(section_id, position)`.
- `cv_attributes`: typed/simple section entries; belongs to a section (`ON DELETE CASCADE`), indexed `section_id`; deferred unique `(section_id, position)`.

`002_add_career_details.sql` defines `career_details`: one row per `cv_item_id` (primary key and FK to `cv_items`, cascade on delete), with four required private fields and timestamps. The corresponding SQLModel is `CareerDetailsModel`. There is no person or shared-employment entity/relationship in these definitions. `DatabaseService.create_db_and_tables()` creates missing tables from current metadata at server startup; the README says changes to existing tables require SQL migrations. The repository contains numbered SQL files, not an Alembic migration ledger.

## Configured database: verified state versus definitions

- The backend configuration points to a PostgreSQL database (`DB_URL`); its value and credentials are intentionally omitted here.
- A read-only connection attempt using the configured setting failed before any query because the execution environment denied network socket access (`PermissionError`). No database rows or schema were read or changed.
- Therefore actual server version, schema contents, applied migration state, and row counts for `cvs`, `cv_sections`, `cv_items`, `cv_attributes`, and `career_details` are **unverified**. Migration files and SQLModel definitions above describe intended/code-defined state only; they do not prove what is applied in the configured database. No migration tracking table is defined in this repository.

## Fixtures and tests

The README identifies `cv-en.json` and `cv-de.json` as English/German versions, `cv-en-varied.json` as a variant, and `cv-en-other-person.json` as a different person. They contain 2, 2, 3, and 2 employment entries respectively. The examples are intended to illustrate matching across language/variation while distinguishing another person; their contents are synthetic.

- `tests/test_cv_clone.py` checks deep clone content preservation and fresh IDs.
- `tests/test_cv_conversion.py` checks CV model/data round trips.
- `tests/test_cv_api.py` checks route/auth surface and has a PostgreSQL-gated persisted workflow covering import, duplicate independence, account ownership, CV edits, and deletion. Its test database must be explicitly configured as a disposable local database.
- There are currently no tests for career-detail routes/service, matching across CVs, propagation, or distinction between repeated employments and different people.

## Gap against the case study

Career details are private to one `cv_items.id`, while each import and duplicate deliberately creates fresh IDs. Consequently equivalent employment entries cannot share or propagate detail updates. Sharing by account alone would risk mixing different people and separate employments. The current data model has neither identity for a person within an account nor identity for a shared real-world employment, and the current tests do not specify matching or propagation behavior. API/CLI surfaces already exist and can remain the compatibility boundary; the matching identity and persistence semantics still need agreement.
