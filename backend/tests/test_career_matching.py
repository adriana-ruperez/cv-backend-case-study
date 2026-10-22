from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from httpx import Request
from openai import APIConnectionError, AuthenticationError

from src.cv._matching.prompts import EmploymentMatchingPrompt
from src.cv._matching.service import EmploymentClassifier
from src.cv._matching.utils import clear_period_separation, exact_employment_match, names_compatible, people_match
from src.cv._matching.views import EmploymentEvidence, EmploymentVerdict, PersonEvidence
from src.llm.service import LLMService
from src.utils.settings import env


def person(
    first: str | None, last: str | None, email: str | None = None, phone: str | None = None, birth: date | None = None
) -> PersonEvidence:
    return PersonEvidence(first, last, email, phone, birth)


def employment(
    employer: str = "Cedar Labs", title: str = "Data analyst", start_year: int | None = 2021,
    start_month: int | None = None, end_year: int | None = 2023, end_month: int | None = None,
) -> EmploymentEvidence:
    return EmploymentEvidence(uuid4(), employer, title, None, None, start_year, start_month, end_year, end_month)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("Maya", "Maya Alexandra", True),
        ("Maya", "Maya Alexandra Sofia Elena", True),
        ("Maya Alexandra", "Maya Alexandra Sofia Elena", True),
        ("Maya Alexandra", "Maya Victoria", False),
        ("Maya", "Mia", False),
    ],
)
def test_name_compatibility_examples(first: str, second: str, expected: bool):
    assert names_compatible(person(first, "Example"), person(second, "Example")) is expected


def test_person_evidence_and_vetoes():
    baseline = person("Máya", "Example Smith", "MAYA@EXAMPLE.TEST", "+34 600 111 222", date(1990, 1, 1))
    assert people_match(baseline, person("Maya Alexandra Sofia", "Smith Example", "maya@example.test"))
    assert people_match(baseline, person("Maya", "Example Smith", phone="0034 600 111 222"))
    assert people_match(baseline, person(None, None, "maya@example.test", "+34600111222"))
    assert not people_match(baseline, person("Mia", "Example Smith", "maya@example.test", "+34600111222"))
    assert not people_match(baseline, person("Maya", "Example Smith", "maya@example.test", birth=date(1991, 1, 1)))
    assert not people_match(baseline, person("Maya", "Example Smith", birth=date(1990, 1, 1)))
    assert not people_match(baseline, person(None, None, "maya@example.test", "600111222"))
    assert not people_match(baseline, person(None, None, "maya@example.test", "+34600111223"))
    assert names_compatible(person("Maya", "Example"), person("Maya", None)) is None


def test_employment_date_precision_and_exact_fast_path():
    year_only = employment()
    month_specific = employment(start_month=6, end_month=11)
    assert not clear_period_separation(year_only, month_specific)
    assert exact_employment_match(year_only, month_specific)
    assert not exact_employment_match(year_only, employment(title="Senior data analyst"))
    assert not exact_employment_match(year_only, employment(employer="Cedar Labs Ltd"))
    assert clear_period_separation(year_only, employment(start_year=2025, end_year=2027))
    assert not clear_period_separation(employment(end_year=2021, end_month=12), employment(start_year=2022, start_month=1))


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_classifier_primary_fallback_and_failure(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "CAREER_MATCHING_MODEL", "gpt-5.6-luna")
    monkeypatch.setattr(env, "CAREER_MATCHING_FALLBACK_MODEL", "gpt-5.4-mini")
    classifier = EmploymentClassifier()
    first = employment(title="Data analyst")
    second = employment(title="Analista de datos")
    same = SimpleNamespace(data=EmploymentVerdict(
        verdict="same", employer_supported=True, role_supported=True,
        period_supported=True, promotion_or_rehire=False,
    ))
    call = AsyncMock(return_value=same)
    monkeypatch.setattr(classifier.llm_service, "call_with_structured_output", call)
    assert await classifier.classify(first, second) == "same"
    assert call.await_count == 1
    kwargs = call.await_args.kwargs
    assert kwargs["model"] == "gpt-5.6-luna"
    assert kwargs["max_output_tokens"] == 256
    assert kwargs["sdk_max_retries"] == kwargs["service_max_retries"] == 0

    call.reset_mock(side_effect=True)
    call.side_effect = [RuntimeError("synthetic failure"), same]
    assert await classifier.classify(first, second) == "same"
    assert [entry.kwargs["model"] for entry in call.await_args_list] == ["gpt-5.6-luna", "gpt-5.4-mini"]

    call.reset_mock(side_effect=True)
    call.side_effect = RuntimeError("synthetic failure")
    assert await classifier.classify(first, second) == "uncertain"
    assert call.await_count == 2


@pytest.mark.anyio
async def test_llm_service_default_call_options_unchanged(monkeypatch: pytest.MonkeyPatch):
    service = LLMService()
    response = SimpleNamespace(
        id="synthetic",
        output_parsed=EmploymentVerdict(
            verdict="same", employer_supported=True, role_supported=True,
            period_supported=True, promotion_or_rehire=False,
        ),
        error=None,
    )
    parse = AsyncMock(return_value=response)
    fake_client = SimpleNamespace(responses=SimpleNamespace(parse=parse), with_options=AsyncMock())
    monkeypatch.setattr(service, "openai_client", fake_client)
    await service.call_with_structured_output(
        model="gpt-5.6-luna", prompt=EmploymentMatchingPrompt(employment(), employment())
    )
    assert parse.await_args.kwargs["max_output_tokens"] == 32_000
    fake_client.with_options.assert_not_called()


@pytest.mark.anyio
async def test_llm_service_matching_call_has_no_stacked_retries(monkeypatch: pytest.MonkeyPatch):
    service = LLMService()
    parse = AsyncMock(side_effect=APIConnectionError(request=Request("POST", "https://example.test")))
    fake_client = SimpleNamespace(responses=SimpleNamespace(parse=parse))
    fake_client.with_options = Mock(return_value=fake_client)
    monkeypatch.setattr(service, "openai_client", fake_client)
    with pytest.raises(APIConnectionError):
        await service.call_with_structured_output(
            model="gpt-5.6-luna",
            prompt=EmploymentMatchingPrompt(employment(), employment()),
            timeout=20,
            sdk_max_retries=0,
            service_max_retries=0,
            max_output_tokens=256,
        )
    assert parse.await_count == 1
    assert fake_client.with_options.call_args_list == [
        (((), {"timeout": 20})),
        (((), {"max_retries": 0})),
    ]


@pytest.mark.anyio
async def test_classifier_authentication_error_does_not_use_fallback(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "CAREER_MATCHING_MODEL", "gpt-5.6-luna")
    monkeypatch.setattr(env, "CAREER_MATCHING_FALLBACK_MODEL", "gpt-5.4-mini")
    classifier = EmploymentClassifier()
    response = SimpleNamespace(status_code=401, headers={}, request=Request("POST", "https://example.test"))
    call = AsyncMock(side_effect=AuthenticationError("synthetic authentication error", response=response, body=None))
    monkeypatch.setattr(classifier.llm_service, "call_with_structured_output", call)
    assert await classifier.classify(employment(), employment(title="Analista de datos")) == "uncertain"
    assert call.await_count == 1
