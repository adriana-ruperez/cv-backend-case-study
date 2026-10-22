# CV workspace backend

A PostgreSQL-backed API and CLI for CVs. Within an account, CVs identified as the same person's versions can share an employment identity. Private career details are stored once per shared employment and can be read or updated through any linked CV entry.

## Setup

Install Python 3.11+, [uv](https://docs.astral.sh/uv/), and Docker Compose. Keep `backend/.env` local; it must provide `OPENAI_API_KEY` for live matching and PDF extraction and may set `DB_URL`. The supplied `.env` may point at the hosted database. Shell environment variables override `.env`, so choose the database explicitly before starting the server or CLI. The file is ignored by Git. Configuration is defined in `backend/src/utils/settings.py`.

For a fresh **local Docker** database, start it from the repository root, then export its asyncpg URL once in the `backend/` shell. Build the URL from the local values in [compose.yaml](compose.yaml); replace the placeholder without recording the URL in this document:

```sh
docker compose up -d --wait db
cd backend
export DB_URL='<local Docker PostgreSQL asyncpg URL>'
uv run server.py
# After stopping the server, commands in this same shell still use the local DB_URL:
uv run cli.py cv list
```

Repeat the export in each new shell that runs local CLI commands. To use the **supplied hosted** configuration instead, explicitly unset `DB_URL` in that shell and run from `backend/`; settings will then read `DB_URL` from `backend/.env`. Do not run local examples or disposable tests against the hosted database. Open [Swagger UI](http://127.0.0.1:8000/docs) while the server is running. Development authentication uses `alice-token` and `bob-token`, which access separate accounts. Stop the server before stopping the Compose database.

The Compose database applies the numbered SQL files in `backend/src/db/migrations/` **only on first initialization**, in order: `001_initial.sql`, `002_add_career_details.sql`, then `003_shared_career_model.sql`. `create_all()` can create missing tables but cannot upgrade existing columns. The hosted demonstration database already received 003; do not replay it there. See [milestone 4](specs/04-validation-and-delivery.md) for its outcome.

For an **existing 001+002 database only**, stop the server, confirm a backup, set `DB_URL` to that intended database in the current shell, and run this from `backend/`. The guard refuses a schema that is already upgraded or does not have the expected old columns. The SQL file contains its own transaction:

```sh
uv run python - <<'PY'
import asyncio
from pathlib import Path

import asyncpg

from src.utils.settings import env


async def main():
    url = env.DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(url, timeout=10)
    try:
        rows = await conn.fetch(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() "
            "AND table_name = ANY($1::text[])",
            ["cvs", "cv_items", "career_details"],
        )
        columns = {(row["table_name"], row["column_name"]) for row in rows}
        new_tables = await conn.fetchval(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = current_schema() "
            "AND table_name = ANY($1::text[])",
            ["people", "shared_employments"],
        )
        if (
            ("career_details", "cv_item_id") not in columns
            or ("cvs", "person_id") in columns
            or ("cv_items", "shared_employment_id") in columns
            or ("career_details", "shared_employment_id") in columns
            or new_tables
        ):
            raise RuntimeError("Expected an unmigrated 001+002 schema; no SQL applied")
        before = await conn.fetchval("SELECT count(*) FROM career_details")
        await conn.execute(Path("src/db/migrations/003_shared_career_model.sql").read_text())
        after = await conn.fetchval("SELECT count(*) FROM career_details")
        if after != before:
            raise RuntimeError("Migration completed but career-detail count changed; investigate")
        print("Migration 003 applied; career-detail row count preserved")
    finally:
        await conn.close()


asyncio.run(main())
PY
```

## Configuration

| Setting | Purpose |
| --- | --- |
| `DB_URL` | PostgreSQL asyncpg connection; defaults to the local Compose database. |
| `OPENAI_API_KEY` | Required for live OpenAI matching and PDF extraction. |
| `CAREER_MATCHING_MODEL` | Primary employment classifier; default `gpt-5.6-luna`. |
| `CAREER_MATCHING_FALLBACK_MODEL` | Classifier fallback; default `gpt-5.4-mini`. |
| `CAREER_MATCHING_JEV_ENABLED` | Optional TypeSafe Jev classifier; defaults to `false`. |
| `TYPESAFE_API_KEY` | Required at startup only when Jev is enabled. |

An unavailable or uncertain semantic classifier does not block a CV import or edit. Matching then relies on deterministic evidence and leaves unresolved entries separate. Jev is optional and disabled by default; its live compatibility and quality have not been verified.

## API and CLI

API request and response schemas are in Swagger UI. Authenticate with a development token. API paths and payloads are unchanged:

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/ping` | Check the database connection. |
| GET | `/cv/` | List the account's CVs. |
| POST | `/cv/create-empty` | Create a CV with `{"language":"en"}`. |
| POST | `/cv/import` | Import structured CV JSON. |
| POST | `/cv/create-from-upload` | Import a PDF, up to 10 MB, as multipart field `file`. |
| GET, PUT, DELETE | `/cv/{cv_id}` | Read, replace editable content, or delete a CV. |
| POST | `/cv/{cv_id}/duplicate` | Copy a CV with fresh public IDs and shared details. |
| GET, PATCH | `/cv/{cv_id}/target-country` | Read or set the target country. |
| GET, PUT, DELETE | `/career-details/{cv_item_id}` | Read, replace, or remove an employment's shared private details. |

Career-detail routes use the employment **item** ID, while the stored detail belongs to its shared employment. CV updates retain IDs for existing sections/items and use `null` for new ones; omitted sections or items are removed. An absent detail GET returns `null`.

Run CLI commands from `backend/` in the shell where you selected `DB_URL`. If you open another shell, export the local URL there before running a command; otherwise the CLI may use the hosted URL from `.env`.

```sh
uv run cli.py cv import examples/cv-en.json
uv run cli.py cv import examples/cv-de.json
uv run cli.py cv import examples/cv-en-varied.json
uv run cli.py cv import examples/cv-en-other-person.json
uv run cli.py cv list
uv run cli.py cv duplicate CV_ID
uv run cli.py cv reconcile
uv run cli.py career-details show CV_ID
uv run cli.py career-details set CV_ID
```

The CLI defaults to Alice; pass `--user bob` to a command to use Bob's account. Import and duplicate print the new CV ID. `career-details show` lists a CV's employment entries and details. `career-details set` lets you choose an entry and enter annual salary, currency, weekly hours, and direct reports; all four are required, and Enter retains an existing value. The examples are synthetic English, German, varied, and different-person CVs. JSON import uses the same matching path as the API. PDF import is also supported with `uv run cli.py cv import /path/to/cv.pdf`; extraction uses OpenAI. `cv reconcile` reassesses stored CVs in one account, including entries initially backfilled as separate identities. It reports joins, ambiguity, and private-detail conflicts. It may invoke the configured classifier and should be run deliberately on the intended account. `--user` selects the account, not the person described by a CV.

## Design rationale

Each CV belongs to one account-scoped person; each employment item links to a person-owned shared employment with at most one private-detail row. Person matching needs compatible names plus matching email or phone, or both contacts when a full name is missing; conflicting known birth dates block it. Employment matching first checks dates and exact evidence, then uses bounded semantic classification for translations and wording differences. Entries link only to one uniquely supported employment. Uncertainty and ambiguous candidates remain separate; conflicting private details are never silently overwritten. Database constraints, account ownership checks, and ordered transactional locks protect links and shared writes. OpenAI uses a bounded primary/fallback path with no stacked matching retries; Jev is disabled by default. Semantic matching can cost requests and cannot guarantee perfect identity resolution. See [matching](specs/02-career-matching.md) and [optional Jev](specs/03-jev-decisions.md).

## Automated validation

Run tests only against the disposable Docker `db-test` database. It initializes migrations 001–003 and uses a temporary data directory. The test settings and database URL below apply to **one pytest command**; they are not exported to your shell and must never point to the hosted database.

```sh
docker compose --profile test up -d --wait db-test
cd backend
env TEST_DB_URL=postgresql+asyncpg://case_study_test@127.0.0.1:55433/case_study_test \
    TEST_MIGRATION_DB_URL=postgresql+asyncpg://case_study_test@127.0.0.1:55433/case_study_test \
    OPENAI_API_KEY=test-key CAREER_MATCHING_JEV_ENABLED=false \
    uv run pytest tests -q --tb=short
uv run pyright
uv run ruff check src tests _cli
cd ..
docker compose --profile test stop db-test
```

Set `TEST_DB_PORT` before starting Compose and adjust both test URLs if port 55433 is occupied. Tests mock external classifiers and do not make paid inference calls. The suite includes migration preservation, matching, shared details, account isolation, API/CLI-related workflows, and PostgreSQL integration. Manual hosted observations and their limits are recorded in [milestone 4](specs/04-validation-and-delivery.md).
