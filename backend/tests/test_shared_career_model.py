import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

import asyncpg
import pytest
from fastapi.testclient import TestClient
from server import app

ALICE = {"Authorization": "Bearer alice-token"}
BOB = {"Authorization": "Bearer bob-token"}
EXAMPLE = Path(__file__).parents[1] / "examples/cv-en.json"
MIGRATIONS = Path(__file__).parents[1] / "src/db/migrations"
DETAILS = {"annual_salary": 123000, "salary_currency": "EUR", "weekly_hours": 40, "direct_reports": 3}


def employment_ids(cv: dict) -> list[str]:
    return [item["id"] for section in cv["sections"] if section["kind"] == "employment" for item in section["employment"]]


def local_test_url(name: str) -> str | None:
    url = os.environ.get(name)
    if url is None:
        return None
    parsed = urlparse(url)
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or not parsed.path.endswith("_test"):
        raise ValueError(f"{name} must point to a local disposable PostgreSQL test database")
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("TEST_DB_URL"), reason="TEST_DB_URL is required")
def test_shared_details_through_api():
    sample = json.loads(EXAMPLE.read_text())
    created: list[tuple[str, dict[str, str]]] = []
    with TestClient(app) as client:
        try:
            original = client.post("/cv/import", json=sample, headers=ALICE).json()
            created.append((original["id"], ALICE))
            original_item = employment_ids(original)[0]
            assert client.put(f"/career-details/{original_item}", json=DETAILS, headers=ALICE).json() == DETAILS

            duplicate = client.post(f"/cv/{original['id']}/duplicate", headers=ALICE).json()
            created.append((duplicate["id"], ALICE))
            duplicate_item = employment_ids(duplicate)[0]
            assert duplicate_item != original_item
            assert client.get(f"/career-details/{duplicate_item}", headers=ALICE).json() == DETAILS

            async def check_one_shared_row():
                url = local_test_url("TEST_DB_URL")
                assert url is not None
                connection = await asyncpg.connect(url)
                try:
                    rows = await connection.fetch(
                        "SELECT shared_employment_id FROM cv_items WHERE id IN ($1, $2)",
                        UUID(original_item),
                        UUID(duplicate_item),
                    )
                    assert len(rows) == 2
                    assert rows[0]["shared_employment_id"] == rows[1]["shared_employment_id"]
                    assert (
                        await connection.fetchval(
                            "SELECT count(*) FROM career_details WHERE shared_employment_id = $1",
                            rows[0]["shared_employment_id"],
                        )
                        == 1
                    )
                finally:
                    await connection.close()

            asyncio.run(check_one_shared_row())

            employment = next(section for section in duplicate["sections"] if section["kind"] == "employment")
            employment["employment"][0]["job_title"] = "Revised title"
            employment["employment"].append(
                {
                    "id": None,
                    "job_title": "New role",
                    "employer": "Separate employer",
                    "city": None,
                    "description": None,
                    "start_date": {"year": 2025, "month": None},
                    "end_date": None,
                }
            )
            edited = client.put(f"/cv/{duplicate['id']}", json=duplicate, headers=ALICE).json()
            assert client.get(f"/career-details/{duplicate_item}", headers=ALICE).json() == DETAILS
            new_item = employment_ids(edited)[-1]
            assert client.get(f"/career-details/{new_item}", headers=ALICE).json() is None

            independent = client.post("/cv/import", json=sample, headers=ALICE).json()
            created.append((independent["id"], ALICE))
            independent_item = employment_ids(independent)[0]
            assert client.get(f"/career-details/{independent_item}", headers=ALICE).json() == DETAILS

            other_account = client.post("/cv/import", json=sample, headers=BOB).json()
            created.append((other_account["id"], BOB))
            assert client.get(f"/career-details/{original_item}", headers=BOB).status_code == 404
            assert client.put(f"/career-details/{original_item}", json=DETAILS, headers=BOB).status_code == 404
            assert client.delete(f"/career-details/{original_item}", headers=BOB).status_code == 404

            updated = {**DETAILS, "annual_salary": 130000}
            assert client.put(f"/career-details/{duplicate_item}", json=updated, headers=ALICE).json() == updated
            assert client.get(f"/career-details/{original_item}", headers=ALICE).json() == updated

            assert client.delete(f"/cv/{original['id']}", headers=ALICE).status_code == 204
            assert client.get(f"/career-details/{duplicate_item}", headers=ALICE).json() == updated
            assert client.delete(f"/career-details/{duplicate_item}", headers=ALICE).status_code == 204
            assert client.get(f"/career-details/{duplicate_item}", headers=ALICE).json() is None
            assert client.put(f"/career-details/{duplicate_item}", json=DETAILS, headers=ALICE).status_code == 200
            assert client.delete(f"/cv/{duplicate['id']}", headers=ALICE).status_code == 204
            assert client.get(f"/career-details/{independent_item}", headers=ALICE).json() == DETAILS
            assert client.delete(f"/cv/{independent['id']}", headers=ALICE).status_code == 204

            async def check_last_link_cleanup():
                url = local_test_url("TEST_DB_URL")
                assert url is not None
                connection = await asyncpg.connect(url)
                try:
                    shared_id = UUID(original_item)
                    assert await connection.fetchval("SELECT count(*) FROM shared_employments WHERE id = $1", shared_id) == 0
                    assert await connection.fetchval("SELECT count(*) FROM career_details WHERE shared_employment_id = $1", shared_id) == 0
                    assert await connection.fetchval("SELECT count(*) FROM people WHERE id = $1", UUID(original["id"])) == 0
                finally:
                    await connection.close()

            asyncio.run(check_last_link_cleanup())
        finally:
            for cv_id, headers in reversed(created):
                client.delete(f"/cv/{cv_id}", headers=headers)


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("TEST_MIGRATION_DB_URL"), reason="TEST_MIGRATION_DB_URL is required")
def test_migration_preserves_existing_details_and_separates_identities():
    url = local_test_url("TEST_MIGRATION_DB_URL")
    assert url is not None

    async def check():
        connection = await asyncpg.connect(url)
        schema = f"shared_career_{uuid4().hex}"
        try:
            await connection.execute(f'CREATE SCHEMA "{schema}"')
            await connection.execute(f'SET search_path TO "{schema}"')
            await connection.execute((MIGRATIONS / "001_initial.sql").read_text())
            await connection.execute((MIGRATIONS / "002_add_career_details.sql").read_text())

            first_cv, second_cv, foreign_cv = (uuid4() for _ in range(3))
            first_section, second_section, foreign_section = (uuid4() for _ in range(3))
            first_item, second_item, foreign_item = (uuid4() for _ in range(3))
            for cv_id, user_id, section_id, item_id in (
                (first_cv, "alice", first_section, first_item),
                (second_cv, "alice", second_section, second_item),
                (foreign_cv, "bob", foreign_section, foreign_item),
            ):
                await connection.execute(
                    """INSERT INTO cvs (id, user_id, cv_language, first_name, last_name,
                       privacy_clause_enabled, signature_enabled, signature_include_date, signature_show_name)
                       VALUES ($1, $2, 'en', '', '', false, false, true, false)""",
                    cv_id,
                    user_id,
                )
                await connection.execute(
                    "INSERT INTO cv_sections (id, cv_id, type, position) VALUES ($1, $2, 'employment', 0)", section_id, cv_id
                )
                await connection.execute("INSERT INTO cv_items (id, section_id, position) VALUES ($1, $2, 0)", item_id, section_id)
            for item_id, salary in ((first_item, 100000), (second_item, 200000), (foreign_item, 300000)):
                await connection.execute(
                    """INSERT INTO career_details (cv_item_id, annual_salary, salary_currency, weekly_hours, direct_reports)
                       VALUES ($1, $2, 'EUR', 40, 1)""",
                    item_id,
                    salary,
                )
            education_section, education_item = uuid4(), uuid4()
            await connection.execute(
                "INSERT INTO cv_sections (id, cv_id, type, position) VALUES ($1, $2, 'education', 1)",
                education_section,
                first_cv,
            )
            await connection.execute(
                "INSERT INTO cv_items (id, section_id, position) VALUES ($1, $2, 0)", education_item, education_section
            )
            await connection.execute(
                """INSERT INTO career_details (cv_item_id, annual_salary, salary_currency, weekly_hours, direct_reports)
                   VALUES ($1, 400000, 'EUR', 40, 1)""",
                education_item,
            )
            migration_sql = (MIGRATIONS / "003_shared_career_model.sql").read_text()
            with pytest.raises(asyncpg.PostgresError):
                await connection.execute(migration_sql)
            await connection.execute("ROLLBACK")
            assert await connection.fetchval("SELECT to_regclass('people')") is None
            assert await connection.fetchval("SELECT count(*) FROM career_details") == 4
            await connection.execute("DELETE FROM career_details WHERE cv_item_id = $1", education_item)
            before = await connection.fetch(
                "SELECT cv_item_id, annual_salary, created_at, updated_at FROM career_details ORDER BY annual_salary"
            )
            await connection.execute(migration_sql)
            after = await connection.fetch(
                "SELECT shared_employment_id, annual_salary, created_at, updated_at FROM career_details ORDER BY annual_salary"
            )
            assert [tuple(row) for row in after] == [tuple(row) for row in before]
            assert await connection.fetchval("SELECT count(*) FROM people") == 3
            assert await connection.fetchval("SELECT count(*) FROM shared_employments") == 3
            assert await connection.fetchval("SELECT count(DISTINCT person_id) FROM cvs") == 3
            assert await connection.fetchval("SELECT count(DISTINCT shared_employment_id) FROM cv_items") == 3
            indexes = await connection.fetch("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            index_names = {row["indexname"] for row in indexes}
            assert {
                "ix_people_user_id",
                "ix_cvs_person_id",
                "ix_shared_employments_person_id",
                "ix_cv_items_shared_employment_id",
            } <= index_names
            constraints = await connection.fetch(
                "SELECT conname FROM pg_constraint WHERE connamespace = current_schema()::regnamespace"
            )
            constraint_names = {row["conname"] for row in constraints}
            assert {
                "fk_cvs_person_account",
                "cv_items_shared_employment_id_fkey",
                "career_details_shared_employment_id_fkey",
            } <= constraint_names
        finally:
            await connection.execute("ROLLBACK")
            await connection.execute("SET search_path TO public")
            await connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await connection.close()

    asyncio.run(check())
