# Milestone 1: shared career model

## 1. Requirements

- Introduce a person identity scoped to one account and a shared employment identity scoped to that person. A CV belongs to one person; each employment `cv_items` row links to one shared employment.
- Store the four private career-detail fields once per shared employment. Reading or changing details through any linked employment item must give the same result.
- Preserve every existing career-detail value and timestamp during migration. Do not infer matches or merge any existing CVs, people, or employment items.
- Keep all API paths, methods, status codes, request bodies, and response shapes, including CV data without identity fields. Keep CLI commands functional.
- Prevent access across accounts and links across people. Define safe deletion of entries, CVs, identities, and details.
- Automatic matching of independently imported CVs is out of scope for this milestone.

## 2. Design of the solution

### Schema and migration

Add `people(id UUID PRIMARY KEY, user_id TEXT NOT NULL)` with an index on `user_id` and a unique key on `(id, user_id)`. Add non-null, indexed `cvs.person_id` with a composite foreign key `(person_id, user_id) -> people(id, user_id)`. Add `shared_employments(id UUID PRIMARY KEY, person_id UUID NOT NULL REFERENCES people(id))`, indexed by `person_id`. Add nullable, indexed `cv_items.shared_employment_id` referencing `shared_employments(id)`; only employment-section items receive a link. Move `career_details` to a non-null `shared_employment_id` primary key/FK with `ON DELETE CASCADE`, retaining the four required fields and timestamps. Existing position, section, and ownership constraints remain.

Use `003_*.sql` in one PostgreSQL transaction, before starting the updated server against an existing database. Backfill **one person per existing CV**, using that CV's UUID as the initial person UUID; backfill **one shared employment per existing employment item**, using that item's UUID as the initial shared employment UUID. Link the rows, then retarget existing `career_details.cv_item_id` to the corresponding shared employment; this one-to-one UUID mapping preserves rows and timestamps without guessing matches. Before changing the detail FK, fail the migration if any detail belongs to a non-employment item. Assert after backfill that every CV and employment item is linked and the detail row count and values are unchanged. Add `NOT NULL` and foreign keys only after backfill. The migration must fail atomically rather than drop or coalesce data. It applies once, as with the existing numbered SQL files.

### Application behavior

- New empty CV, structured import, and PDF import create a new person for that CV and a new shared employment for each employment entry. Independent imports remain independent until milestone 2.
- Duplication creates fresh public CV/section/item IDs but carries the source `person_id` and each source employment's `shared_employment_id`; detail rows are not copied. The new CV sees the source details immediately. `parent_cv_id` remains lineage metadata, not the ownership key.
- CV edits preserve `person_id` and shared links for retained employment item IDs. New employment items get new shared employments under the CV's person. Removing an item or section removes only its link; before committing, delete a shared employment and its detail row only if no items reference it. Deleting a CV follows the same rule. Delete a person only after its last CV and shared employment are gone. A retained item whose title/dates change keeps its identity in this milestone; matching/reconciliation is deferred.
- `CareerDetailsService` continues to require an account-owned employment item. It follows the item link to a shared employment and verifies that this employment belongs to the CV's person. GET returns the shared detail object or `null`. PUT validates the same four-field body and atomically upserts the shared row, locking the shared employment for concurrent writes. DELETE removes that shared row (204 even when absent). An unknown, non-employment, or foreign-account item remains a 404. The existing CLI uses this service without a command or format change.
- Use one consistent lock order: CV mutations and duplication lock the owned CV row first, then affected shared employment rows in UUID order; detail PUT/DELETE lock their shared employment row. Flush entry deletions before orphan checks, and perform identity creation, link changes, detail writes, and cleanup in the same transaction. This serializes duplication with edits/deletion and detail writes with final-link cleanup. Never expose person or shared employment IDs in CV API contracts. The application must reject any proposed link whose person differs from the CV's person; schema foreign keys prevent dangling links, while service ownership checks enforce the cross-table person rule.

## 3. Acceptance criteria

1. An existing database with details migrates with identical CV/item IDs, detail values and timestamps, and one distinct person per original CV and one distinct shared employment per original employment item. Counts are preserved; invalid pre-migration detail ownership aborts without partial writes.
2. Two items linked to the same shared employment return identical details. PUT or DELETE through either item is visible through the other. An employment with no saved details returns `null`.
3. A duplicate has fresh public IDs, shares the source person/employments/details, and keeps sharing after the source CV is deleted. An independent import, even with identical text, receives separate identities and details.
4. Existing and new CV edits preserve links for retained item IDs, assign separate identities to new employment items, and clean up details only when the final linked item is removed. Other section types cannot acquire employment details through the API.
5. Account A cannot read, write, delete, or link Account B's details; separate people within one account cannot share an employment through application writes. Existing API/CLI contracts and unrelated CV behaviors still work.

## 4. Validation

Use the dedicated `db-test` Docker Compose service, which applies migrations 001–003 on a disposable tmpfs database. The migration test creates an isolated schema in that database, applies 001/002, seeds rows across two accounts and distinct CVs, verifies that an invalid non-employment detail aborts 003 atomically, then applies 003 to valid rows and checks IDs, counts, values, timestamps, foreign keys, and indexes. Exercise GET/PUT/DELETE through two linked entries, cross-account access, same-account different-person isolation, duplication, import, edit, and last-link deletion through the existing API. Run focused existing CV workflow checks and type checking. Never point these tests at the configured non-disposable database.

Reproduce from the repository root (change `TEST_DB_PORT` if 55433 is occupied):

```sh
export TEST_DB_PORT=55433
docker compose --profile test up -d --wait db-test
cd backend
export TEST_DB_URL="postgresql+asyncpg://case_study_test@127.0.0.1:${TEST_DB_PORT}/case_study_test"
export TEST_MIGRATION_DB_URL="$TEST_DB_URL"
export OPENAI_API_KEY=test-key
uv run pytest tests/test_shared_career_model.py tests/test_cv_api.py tests/test_cv_clone.py tests/test_cv_conversion.py -q
uv run pyright
uv run ruff check src tests
cd ..
docker compose --profile test stop db-test
```

## 5. Trade-offs and known limitations

- The migration deliberately leaves pre-existing duplicate CVs independent, even when they describe the same person. Milestone 2 will determine matches and reconcile identities.
- Until matching exists, an edit that replaces an employment item ID creates a new identity; retained IDs preserve their links. Text changes to a retained item do not automatically split it from a shared employment. Milestone 2 must reassess person and employment links after relevant edits, not only at import time.
- The cross-table rule that an item's shared employment belongs to its CV's person is enforced in application transactions, not by a simple PostgreSQL foreign key. Direct SQL changes that bypass the service must maintain that rule.
