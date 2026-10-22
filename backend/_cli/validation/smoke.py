import asyncio
import copy
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID

import asyncpg
import typer
from fastapi.testclient import TestClient
from openai.resources.responses import AsyncResponses
from server import app

from src.cv.service import CVService
from src.utils.settings import env

ALICE = {"Authorization": "Bearer alice-token"}
BOB = {"Authorization": "Bearer bob-token"}
EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
DETAILS = {"annual_salary": 110000, "salary_currency": "EUR", "weekly_hours": 40, "direct_reports": 2}
MAX_OPENAI_REQUESTS = 4


class OpenAIRequestBudgetExceeded(BaseException):
    pass


async def _connect() -> asyncpg.Connection:
    return await asyncpg.connect(env.DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1), timeout=10)


async def _preflight():
    conn = await _connect()
    try:
        async with conn.transaction(readonly=True):
            tables = await conn.fetch(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = current_schema() AND table_name = ANY($1::text[])",
                ["cvs", "cv_sections", "cv_items", "cv_attributes", "career_details", "people", "shared_employments"],
            )
            required_tables = {"cvs", "cv_sections", "cv_items", "cv_attributes", "career_details", "people", "shared_employments"}
            if {row["table_name"] for row in tables} != required_tables:
                raise RuntimeError("Hosted schema is incomplete; smoke run stopped")
            columns = await conn.fetch(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = ANY($1::text[])",
                ["cvs", "cv_items", "career_details"],
            )
            found = {(row["table_name"], row["column_name"]) for row in columns}
            expected = {
                ("cvs", "person_id"),
                ("cv_items", "shared_employment_id"),
                ("career_details", "shared_employment_id"),
            }
            if not expected <= found or ("career_details", "cv_item_id") in found:
                raise RuntimeError("Hosted schema needs migration 003 before the smoke run")
            if await conn.fetchval("SELECT count(*) FROM cvs WHERE user_id = 'alice'"):
                raise RuntimeError("Alice already has CVs; smoke run stopped to preserve existing identity links")
    finally:
        await conn.close()


async def _links(cv_ids: list[str]) -> dict[str, tuple[UUID, list[UUID]]]:
    conn = await _connect()
    try:
        async with conn.transaction(readonly=True):
            rows = await conn.fetch(
                "SELECT c.id, c.person_id, i.shared_employment_id "
                "FROM cvs c JOIN cv_sections s ON s.cv_id = c.id AND s.type = 'employment' "
                "JOIN cv_items i ON i.section_id = s.id "
                "WHERE c.user_id = 'alice' AND c.id = ANY($1::uuid[]) "
                "ORDER BY c.id, i.position",
                [UUID(cv_id) for cv_id in cv_ids],
            )
            result: dict[str, tuple[UUID, list[UUID]]] = {}
            for row in rows:
                cv_id = str(row["id"])
                if cv_id not in result:
                    result[cv_id] = (row["person_id"], [])
                result[cv_id][1].append(row["shared_employment_id"])
            return result
    finally:
        await conn.close()


def _employment_ids(cv: dict[str, Any]) -> list[str]:
    return [item["id"] for section in cv["sections"] if section["kind"] == "employment" for item in section["employment"]]


def _expect(response: Any, status: int, label: str) -> Any:
    if response.status_code != status:
        raise RuntimeError(f"{label} returned HTTP {response.status_code}; expected {status}")
    return response.json() if response.content else {}


def run_smoke():
    """Run bounded hosted matching checks with the existing Alice and Bob accounts."""
    report: dict[str, Any] = {"status": "not_started", "openai_attempts": [], "checks": {}, "created_cv_ids": []}
    created: list[str] = report["created_cv_ids"]
    attempts: list[dict[str, Any]] = report["openai_attempts"]
    checks: dict[str, bool] = report["checks"]
    hostname = urlsplit(env.DB_URL).hostname
    if (
        env.CAREER_MATCHING_JEV_ENABLED
        or os.environ.get("TEST_DB_URL")
        or os.environ.get("TEST_MIGRATION_DB_URL")
        or hostname in {"localhost", "127.0.0.1", "::1"}
        or env.OPENAI_API_KEY.get_secret_value() == "test-key"
        or not env.CAREER_MATCHING_MODEL.strip()
    ):
        report.update(
            status="blocked",
            error="Hosted database, real OpenAI primary, disabled Jev, and no test database variables are required",
        )
        typer.echo(json.dumps(report, sort_keys=True))
        raise typer.Exit(1)
    try:
        asyncio.run(_preflight())
    except Exception as error:
        report.update(status="blocked", error_type=type(error).__name__, error=str(error) if isinstance(error, RuntimeError) else None)
        typer.echo(json.dumps(report, sort_keys=True))
        raise typer.Exit(1) from None

    original_parse = AsyncResponses.parse

    async def metered_parse(resource: AsyncResponses, *args: Any, **kwargs: Any) -> Any:
        if len(attempts) >= MAX_OPENAI_REQUESTS:
            raise OpenAIRequestBudgetExceeded()
        attempt: dict[str, Any] = {"model": kwargs.get("model"), "outcome": "started", "usage": None}
        attempts.append(attempt)
        try:
            response = await original_parse(resource, *args, **kwargs)
            attempt["outcome"] = "success"
            attempt["usage"] = response.usage.model_dump() if response.usage is not None else None
            return response
        except Exception as error:
            attempt["outcome"] = "failed"
            attempt["error_type"] = type(error).__name__
            raise

    with patch.object(AsyncResponses, "parse", metered_parse):
        with TestClient(app) as client:
            try:
                baseline = _expect(client.get("/cv/", headers=ALICE), 200, "Alice list")
                if baseline:
                    raise RuntimeError("Alice acquired CVs after preflight; smoke run stopped")
                report["status"] = "running"
                cvs: dict[str, dict[str, Any]] = {}
                for label, filename in (
                    ("en", "cv-en.json"), ("de", "cv-de.json"),
                    ("varied", "cv-en-varied.json"), ("other", "cv-en-other-person.json"),
                ):
                    sample = json.loads((EXAMPLES / filename).read_text())
                    cv = _expect(client.post("/cv/import", json=sample, headers=ALICE), 201, f"Import {label}")
                    cvs[label] = cv
                    created.append(cv["id"])

                links = asyncio.run(_links(created))
                en, de, varied, other = (links[cvs[label]["id"]] for label in ("en", "de", "varied", "other"))
                checks["same_person_first_three"] = en[0] == de[0] == varied[0]
                checks["other_person_separate"] = other[0] != en[0]
                checks["two_employments_shared"] = en[1] == de[1] == varied[1][:2]
                checks["varied_extra_separate"] = varied[1][2] not in en[1]
                checks["other_employment_separate"] = not set(other[1]) & set(en[1])

                en_item = _employment_ids(cvs["en"])[0]
                de_item = _employment_ids(cvs["de"])[0]
                varied_item = _employment_ids(cvs["varied"])[0]
                other_item = _employment_ids(cvs["other"])[0]
                _expect(client.put(f"/career-details/{en_item}", json=DETAILS, headers=ALICE), 200, "Alice detail PUT")
                checks["german_detail_propagates"] = client.get(f"/career-details/{de_item}", headers=ALICE).json() == DETAILS
                checks["varied_detail_propagates"] = client.get(f"/career-details/{varied_item}", headers=ALICE).json() == DETAILS
                checks["different_person_isolated"] = client.get(f"/career-details/{other_item}", headers=ALICE).json() is None
                checks["bob_get_rejected"] = client.get(f"/career-details/{en_item}", headers=BOB).status_code == 404
                checks["bob_put_rejected"] = client.put(f"/career-details/{en_item}", json=DETAILS, headers=BOB).status_code == 404
                checks["bob_delete_rejected"] = client.delete(f"/career-details/{en_item}", headers=BOB).status_code == 404
                checks["bob_did_not_change_details"] = client.get(f"/career-details/{en_item}", headers=ALICE).json() == DETAILS

                duplicate = _expect(client.post(f"/cv/{cvs['en']['id']}/duplicate", headers=ALICE), 201, "Duplicate")
                created.append(duplicate["id"])
                duplicate_item = _employment_ids(duplicate)[0]
                checks["duplicate_has_fresh_ids"] = duplicate["id"] != cvs["en"]["id"] and duplicate_item != en_item
                checks["duplicate_shares_details"] = client.get(f"/career-details/{duplicate_item}", headers=ALICE).json() == DETAILS

                edited = copy.deepcopy(cvs["de"])
                employment = next(section for section in edited["sections"] if section["kind"] == "employment")
                employment["employment"][0]["start_date"] = {"year": 2010, "month": 1}
                employment["employment"][0]["end_date"] = {"year": 2011, "month": 1}
                _expect(client.put(f"/cv/{edited['id']}", json=edited, headers=ALICE), 200, "Identity-relevant edit")
                checks["edit_detaches_details"] = client.get(f"/career-details/{de_item}", headers=ALICE).json() is None
                _expect(client.put(f"/cv/{cvs['de']['id']}", json=cvs["de"], headers=ALICE), 200, "Restore edit")
                if client.portal is None:
                    raise RuntimeError("TestClient portal unavailable for reconciliation")
                result = client.portal.call(CVService().reconcile_account, "alice")
                report["reconciliation"] = {
                    "people_joined": result.people_joined,
                    "employments_joined": result.employments_joined,
                    "ambiguous": result.ambiguous,
                    "detail_conflicts": result.detail_conflicts,
                }
                checks["restored_detail_propagates"] = client.get(f"/career-details/{de_item}", headers=ALICE).json() == DETAILS
                report["status"] = "completed" if all(checks.values()) else "completed_with_failures"
            except OpenAIRequestBudgetExceeded:
                report["status"] = "openai_request_limit_reached"
            except Exception as error:
                report.update(status="failed", error_type=type(error).__name__)
            finally:
                failed_cleanup: list[str] = []
                for cv_id in reversed(created):
                    try:
                        if client.delete(f"/cv/{cv_id}", headers=ALICE).status_code != 204:
                            failed_cleanup.append(cv_id)
                    except Exception:
                        failed_cleanup.append(cv_id)
                report["cleanup_failed_cv_ids"] = failed_cleanup
                try:
                    remaining = _expect(client.get("/cv/", headers=ALICE), 200, "Final Alice list")
                    report["alice_cv_ids_after_cleanup"] = [cv["id"] for cv in remaining]
                except Exception as error:
                    report["cleanup_check_error_type"] = type(error).__name__
                if failed_cleanup or report.get("alice_cv_ids_after_cleanup"):
                    report["status"] = "cleanup_incomplete"
    typer.echo(json.dumps(report, sort_keys=True))
    if report["status"] != "completed":
        raise typer.Exit(1)
