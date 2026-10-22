import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from src.cv._matching._jev.service import JevEmploymentClassifier
from src.cv._matching.service import EmploymentClassifier
from src.cv._matching.views import EmploymentEvidence
from src.utils.settings import Settings, env


def employment(title: str = "Engineer") -> EmploymentEvidence:
    return EmploymentEvidence(uuid4(), "North Works", title, "North City", "Built tools", 2020, None, 2022, None)


def answer(
    employer: float = 0.99, role: float = 0.99, period: float = 0.99,
    distinct: float = 0.01, rehire: float = 0.01,
) -> dict[str, object]:
    values = dict(
        same_employer=employer, same_underlying_role=role, compatible_period=period,
        distinct_role_or_promotion_evidence=distinct, separate_period_or_rehire_evidence=rehire,
    )
    return {"model": "jev-test", "answers": {key: {"type": "noul", "noul": value} for key, value in values.items()}}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_jev_startup_configuration(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    assert Settings(_env_file=None, CAREER_MATCHING_JEV_ENABLED=False).TYPESAFE_API_KEY is None
    with pytest.raises(ValidationError, match="TYPESAFE_API_KEY is required"):
        Settings(_env_file=None, CAREER_MATCHING_JEV_ENABLED=True)
    with pytest.raises(ValidationError, match="TYPESAFE_API_KEY is required"):
        Settings(_env_file=None, CAREER_MATCHING_JEV_ENABLED=True, TYPESAFE_API_KEY="  ")
    assert Settings(_env_file=None, CAREER_MATCHING_JEV_ENABLED=True, TYPESAFE_API_KEY="invalid-key").CAREER_MATCHING_JEV_ENABLED
    with pytest.raises(ValidationError, match="probability thresholds"):
        Settings(_env_file=None, CAREER_MATCHING_JEV_NO_MAX=0.9, CAREER_MATCHING_JEV_YES_MIN=0.8)


@pytest.mark.anyio
async def test_disabled_keeps_openai_path(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "CAREER_MATCHING_JEV_ENABLED", False)
    classifier = EmploymentClassifier()
    assert classifier.jev_service is None
    monkeypatch.setattr(classifier, "_classify_openai", AsyncMock(return_value="different"))
    assert await classifier.classify(employment(), employment("Engineer II")) == "different"
    classifier._classify_openai.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("body", "expected", "openai_calls"),
    [
        (answer(), "same", 0),
        (answer(employer=0.01, role=0.4, period=0.6), "different", 0),
        (answer(role=0.01, distinct=0.99), "different", 0),
        (answer(period=0.01, rehire=0.99), "different", 0),
        (answer(role=0.99, distinct=0.99), "uncertain", 1),
        (answer(employer=0.5), "uncertain", 1),
        ({"model": "jev-test", "answers": {}}, "uncertain", 1),
        ({"model": "jev-test", "answers": {"same_employer": {"type": "noul", "noul": True}}}, "uncertain", 1),
        ({"model": "jev-test", "answers": {**answer()["answers"], "same_employer": {"type": "noul", "noul": 2}}}, "uncertain", 1),
        ({"model": "jev-test", "answers": {**answer()["answers"], "same_employer": {"type": "choice", "noul": 0.99}}}, "uncertain", 1),
        (
            {"model": "jev-test", "answers": {**answer()["answers"], "same_employer": {"type": "noul", "noul": float("nan")}}},
            "uncertain", 1,
        ),
    ],
)
async def test_jev_decision_and_fallback(monkeypatch: pytest.MonkeyPatch, body: dict[str, object], expected: str, openai_calls: int):
    monkeypatch.setattr(env, "TYPESAFE_API_KEY", Settings(_env_file=None, TYPESAFE_API_KEY="synthetic-key").TYPESAFE_API_KEY)
    monkeypatch.setattr(env, "CAREER_MATCHING_JEV_ENABLED", True)
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=body)

    classifier = EmploymentClassifier()
    classifier.jev_service = JevEmploymentClassifier(httpx.MockTransport(respond))
    fallback = AsyncMock(return_value="uncertain")
    monkeypatch.setattr(classifier, "_classify_openai", fallback)
    assert await classifier.classify(employment(), employment("Engineer II")) == expected
    assert fallback.await_count == openai_calls
    assert len(requests) == 1
    payload = json.loads(requests[0].content)
    assert len(payload["questions"]) == 5
    assert requests[0].url.path == "/v1/systemone"
    assert "synthetic-key" not in str(payload)
    assert "item_id" not in str(payload)


@pytest.mark.anyio
async def test_jev_client_closes_after_success_and_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "TYPESAFE_API_KEY", Settings(_env_file=None, TYPESAFE_API_KEY="synthetic-key").TYPESAFE_API_KEY)

    class ClosingTransport(httpx.MockTransport):
        def __init__(self, response: httpx.Response):
            super().__init__(lambda request: response)
            self.closed = False

        async def aclose(self):
            self.closed = True
            await super().aclose()

    for response in (httpx.Response(200, json=answer()), httpx.Response(401)):
        transport = ClosingTransport(response)
        result = await JevEmploymentClassifier(transport).classify(employment(), employment("Engineer II"))
        assert result in {"same", "uncertain"}
        assert transport.closed


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 422, 429, 529])
async def test_jev_http_errors_fall_back(monkeypatch: pytest.MonkeyPatch, status: int):
    monkeypatch.setattr(env, "TYPESAFE_API_KEY", Settings(_env_file=None, TYPESAFE_API_KEY="synthetic-key").TYPESAFE_API_KEY)
    monkeypatch.setattr(env, "CAREER_MATCHING_JEV_ENABLED", True)
    classifier = EmploymentClassifier()
    classifier.jev_service = JevEmploymentClassifier(httpx.MockTransport(lambda request: httpx.Response(status)))
    fallback = AsyncMock(return_value="uncertain")
    monkeypatch.setattr(classifier, "_classify_openai", fallback)
    assert await classifier.classify(employment(), employment("Engineer II")) == "uncertain"
    fallback.assert_awaited_once()


@pytest.mark.anyio
async def test_jev_transport_timeout_and_deterministic_shortcut(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "TYPESAFE_API_KEY", Settings(_env_file=None, TYPESAFE_API_KEY="synthetic-key").TYPESAFE_API_KEY)
    monkeypatch.setattr(env, "CAREER_MATCHING_JEV_ENABLED", True)

    async def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("synthetic", request=request)

    classifier = EmploymentClassifier()
    classifier.jev_service = JevEmploymentClassifier(httpx.MockTransport(slow))
    fallback = AsyncMock(return_value="uncertain")
    monkeypatch.setattr(classifier, "_classify_openai", fallback)
    assert await classifier.classify(employment(), employment()) == "same"
    fallback.assert_not_awaited()
    assert await classifier.classify(employment(), employment("Engineer II")) == "uncertain"
    fallback.assert_awaited_once()
