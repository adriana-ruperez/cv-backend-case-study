import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID

import asyncpg
import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from server import app

from src.cv._matching._jev.service import JevEmploymentClassifier
from src.cv.service import CVService
from src.utils.settings import env

ALICE = {"Authorization": "Bearer alice-token"}
BOB = {"Authorization": "Bearer bob-token"}
EXAMPLES = Path(__file__).parents[1] / "examples"
DETAILS = {"annual_salary": 110000, "salary_currency": "EUR", "weekly_hours": 40, "direct_reports": 2}


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("TEST_DB_URL"), reason="TEST_DB_URL is required")
def test_enabled_jev_decision_links_imported_employments(monkeypatch: pytest.MonkeyPatch):
    sample = json.loads((EXAMPLES / "cv-en.json").read_text())
    varied = json.loads(json.dumps(sample))
    section = next(section for section in varied["sections"] if section["kind"] == "employment")
    section["employment"][0]["job_title"] = "Expanded specialist role"
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        payload = json.loads(request.content)
        first = payload["state"]["first"]
        second = payload["state"]["second"]
        same_period = first["start"] == second["start"] and first["end"] == second["end"]
        values = {
            "same_employer": 0.99,
            "same_underlying_role": 0.99,
            "compatible_period": 0.99 if same_period else 0.01,
            "distinct_role_or_promotion_evidence": 0.01,
            "separate_period_or_rehire_evidence": 0.01 if same_period else 0.99,
        }
        answers = {key: {"type": "noul", "noul": values[key]} for key in payload["questions"]}
        return httpx.Response(200, json={"model": "jev-test", "answers": answers})

    monkeypatch.setattr(env, "TYPESAFE_API_KEY", SecretStr("synthetic-key"))
    monkeypatch.setattr(CVService().identity_service.classifier, "jev_service", JevEmploymentClassifier(httpx.MockTransport(respond)))
    created: list[str] = []
    with TestClient(app) as client:
        try:
            first = client.post("/cv/import", json=sample, headers=ALICE).json()
            second = client.post("/cv/import", json=varied, headers=ALICE).json()
            created.extend((first["id"], second["id"]))
            links = asyncio.run(linked_ids(created))
            assert requests
            assert links[UUID(first["id"])][0] == links[UUID(second["id"])][0]
            assert links[UUID(first["id"])][1][0] == links[UUID(second["id"])][1][0]
        finally:
            for cv_id in reversed(created):
                client.delete(f"/cv/{cv_id}", headers=ALICE)


def employment_ids(cv: dict) -> list[str]:
    return [item["id"] for section in cv["sections"] if section["kind"] == "employment" for item in section["employment"]]


def _connection_url() -> str:
    value = os.environ["TEST_DB_URL"]
    parsed = urlparse(value)
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or not parsed.path.endswith("_test"):
        raise ValueError("TEST_DB_URL must name a local disposable test database")
    return value.replace("postgresql+asyncpg://", "postgresql://", 1)


async def linked_ids(cv_ids: list[str]) -> dict[UUID, tuple[UUID, list[UUID]]]:
    connection = await asyncpg.connect(_connection_url())
    try:
        rows = await connection.fetch(
            """SELECT c.id, c.person_id, i.shared_employment_id
               FROM cvs c JOIN cv_sections s ON s.cv_id = c.id AND s.type = 'employment'
               JOIN cv_items i ON i.section_id = s.id
               WHERE c.id = ANY($1::uuid[]) ORDER BY c.id, i.position""",
            [UUID(value) for value in cv_ids],
        )
        result: dict[UUID, tuple[UUID, list[UUID]]] = {}
        for row in rows:
            cv_id = row["id"]
            if cv_id not in result:
                result[cv_id] = (row["person_id"], [])
            result[cv_id][1].append(row["shared_employment_id"])
        return result
    finally:
        await connection.close()


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("TEST_DB_URL"), reason="TEST_DB_URL is required")
def test_four_cvs_reconcile_and_propagate(monkeypatch: pytest.MonkeyPatch):
    async def semantic_verdict(first, aliases):
        return [
            "same" if (first.start_year, first.end_year) == (second.start_year, second.end_year) else "different"
            for second in aliases
        ]

    monkeypatch.setattr(CVService().identity_service.classifier, "classify_group", semantic_verdict)
    created: list[tuple[str, dict[str, str]]] = []
    with TestClient(app) as client:
        try:
            cvs = []
            for filename in ("cv-en.json", "cv-de.json", "cv-en-varied.json", "cv-en-other-person.json"):
                response = client.post("/cv/import", json=json.loads((EXAMPLES / filename).read_text()), headers=ALICE)
                assert response.status_code == 201
                cv = response.json()
                cvs.append(cv)
                created.append((cv["id"], ALICE))
            ids = asyncio.run(linked_ids([cv["id"] for cv in cvs]))
            english, german, varied, other = (ids[UUID(cv["id"])] for cv in cvs)
            assert english[0] == german[0] == varied[0]
            assert other[0] != english[0]
            assert english[1] == german[1] == varied[1][:2]
            assert varied[1][2] not in english[1]
            assert other[1][0] not in english[1]

            first_item = employment_ids(cvs[0])[0]
            german_item = employment_ids(cvs[1])[0]
            varied_item = employment_ids(cvs[2])[0]
            other_item = employment_ids(cvs[3])[0]
            assert client.put(f"/career-details/{first_item}", json=DETAILS, headers=ALICE).status_code == 200
            assert client.get(f"/career-details/{german_item}", headers=ALICE).json() == DETAILS
            assert client.get(f"/career-details/{varied_item}", headers=ALICE).json() == DETAILS
            assert client.get(f"/career-details/{other_item}", headers=ALICE).json() is None

            foreign = client.post("/cv/import", json=json.loads((EXAMPLES / "cv-en.json").read_text()), headers=BOB).json()
            created.append((foreign["id"], BOB))
            assert client.get(f"/career-details/{first_item}", headers=BOB).status_code == 404
            assert client.get(f"/career-details/{employment_ids(foreign)[0]}", headers=BOB).json() is None

            before = asyncio.run(linked_ids([cv["id"] for cv in cvs]))
            assert client.portal is not None
            client.portal.call(CVService().reconcile_account, "alice")
            after = asyncio.run(linked_ids([cv["id"] for cv in cvs]))
            assert before == after

            edited = cvs[1]
            section = next(section for section in edited["sections"] if section["kind"] == "employment")
            section["employment"][0]["start_date"] = {"year": 2010, "month": 1}
            section["employment"][0]["end_date"] = {"year": 2011, "month": 1}
            assert client.put(f"/cv/{edited['id']}", json=edited, headers=ALICE).status_code == 200
            assert client.get(f"/career-details/{german_item}", headers=ALICE).json() is None
            assert client.get(f"/career-details/{first_item}", headers=ALICE).json() == DETAILS
        finally:
            for cv_id, headers in reversed(created):
                client.delete(f"/cv/{cv_id}", headers=headers)


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("TEST_DB_URL"), reason="TEST_DB_URL is required")
def test_reconciliation_keeps_conflicting_details(monkeypatch: pytest.MonkeyPatch):
    sample = json.loads((EXAMPLES / "cv-en.json").read_text())
    changed = json.loads((EXAMPLES / "cv-en.json").read_text())
    employment = next(section for section in changed["sections"] if section["kind"] == "employment")
    employment["employment"][0]["job_title"] = "Expanded specialist role"
    created: list[str] = []
    with TestClient(app) as client:
        try:
            first = client.post("/cv/import", json=sample, headers=ALICE).json()
            created.append(first["id"])
            second = client.post("/cv/import", json=changed, headers=ALICE).json()
            created.append(second["id"])
            first_item = employment_ids(first)[0]
            second_item = employment_ids(second)[0]
            first_details = DETAILS
            second_details = {**DETAILS, "annual_salary": DETAILS["annual_salary"] + 1000}
            assert client.put(f"/career-details/{first_item}", json=first_details, headers=ALICE).status_code == 200
            assert client.put(f"/career-details/{second_item}", json=second_details, headers=ALICE).status_code == 200

            async def supported(first, aliases):
                return [
                    "same" if (first.start_year, first.end_year) == (second.start_year, second.end_year) else "different"
                    for second in aliases
                ]

            monkeypatch.setattr(CVService().identity_service.classifier, "classify_group", supported)
            assert client.portal is not None
            result = client.portal.call(CVService().reconcile_account, "alice")
            assert result.detail_conflicts >= 1
            links = asyncio.run(linked_ids(created))
            assert links[UUID(first["id"])][1][0] != links[UUID(second["id"])][1][0]
            assert client.get(f"/career-details/{first_item}", headers=ALICE).json() == first_details
            assert client.get(f"/career-details/{second_item}", headers=ALICE).json() == second_details
        finally:
            for cv_id in reversed(created):
                client.delete(f"/cv/{cv_id}", headers=ALICE)


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("TEST_DB_URL"), reason="TEST_DB_URL is required")
def test_person_edit_splits_and_rejoins_without_leaking_details():
    sample = json.loads((EXAMPLES / "cv-en.json").read_text())
    created: list[str] = []
    with TestClient(app) as client:
        try:
            first = client.post("/cv/import", json=sample, headers=ALICE).json()
            second = client.post("/cv/import", json=sample, headers=ALICE).json()
            created.extend((first["id"], second["id"]))
            first_item = employment_ids(first)[0]
            second_item = employment_ids(second)[0]
            assert client.put(f"/career-details/{first_item}", json=DETAILS, headers=ALICE).status_code == 200

            edited = json.loads(json.dumps(second))
            original_first_name = edited["personal_details"]["first_name"]
            edited["personal_details"]["first_name"] = "Unrelated"
            response = client.put(f"/cv/{second['id']}", json=edited, headers=ALICE)
            assert response.status_code == 200
            assert client.get(f"/career-details/{second_item}", headers=ALICE).json() is None
            assert client.get(f"/career-details/{first_item}", headers=ALICE).json() == DETAILS
            split = asyncio.run(linked_ids(created))
            assert split[UUID(first["id"])][0] != split[UUID(second["id"])][0]

            edited = response.json()
            edited["personal_details"]["first_name"] = original_first_name
            response = client.put(f"/cv/{second['id']}", json=edited, headers=ALICE)
            assert response.status_code == 200
            joined = asyncio.run(linked_ids(created))
            assert joined[UUID(first["id"])][0] == joined[UUID(second["id"])][0]
            assert client.get(f"/career-details/{second_item}", headers=ALICE).json() == DETAILS
        finally:
            for cv_id in reversed(created):
                client.delete(f"/cv/{cv_id}", headers=ALICE)


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("TEST_DB_URL"), reason="TEST_DB_URL is required")
def test_reconciliation_links_separately_backfilled_identities():
    sample = json.loads((EXAMPLES / "cv-en.json").read_text())
    altered = json.loads((EXAMPLES / "cv-en.json").read_text())
    altered["personal_details"]["email"] = "separate@example.test"
    altered["personal_details"]["phone"] = "999000000"
    created: list[str] = []
    with TestClient(app) as client:
        try:
            first = client.post("/cv/import", json=sample, headers=ALICE).json()
            second = client.post("/cv/import", json=altered, headers=ALICE).json()
            created.extend((first["id"], second["id"]))
            initial = asyncio.run(linked_ids(created))
            assert initial[UUID(first["id"])][0] != initial[UUID(second["id"])][0]
            first_item = employment_ids(first)[0]
            second_item = employment_ids(second)[0]
            assert client.put(f"/career-details/{first_item}", json=DETAILS, headers=ALICE).status_code == 200

            async def restore_contact():
                connection = await asyncpg.connect(_connection_url())
                try:
                    await connection.execute(
                        "UPDATE cvs SET email = $1, phone = $2 WHERE id = $3",
                        first["personal_details"]["email"],
                        first["personal_details"]["phone"],
                        UUID(second["id"]),
                    )
                finally:
                    await connection.close()

            asyncio.run(restore_contact())
            assert client.portal is not None
            result = client.portal.call(CVService().reconcile_account, "alice")
            assert result.people_joined == 1
            joined = asyncio.run(linked_ids(created))
            assert joined[UUID(first["id"])][0] == joined[UUID(second["id"])][0]
            assert joined[UUID(first["id"])][1][0] == joined[UUID(second["id"])][1][0]
            assert client.get(f"/career-details/{second_item}", headers=ALICE).json() == DETAILS
            repeated = client.portal.call(CVService().reconcile_account, "alice")
            assert repeated.people_joined == repeated.employments_joined == 0
        finally:
            for cv_id in reversed(created):
                client.delete(f"/cv/{cv_id}", headers=ALICE)
