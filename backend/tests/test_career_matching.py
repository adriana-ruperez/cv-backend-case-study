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
from src.cv._matching.views import EmploymentEvidence, EmploymentVerdict, EmploymentVerdictBatch, IndexedEmploymentVerdict, PersonEvidence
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


def batch_answer(*verdicts: str) -> SimpleNamespace:
    return SimpleNamespace(data=EmploymentVerdictBatch(verdicts=[
        IndexedEmploymentVerdict(
            candidate_index=index,
            verdict=verdict, employer_supported=verdict != "different", role_supported=verdict != "different",
            period_supported=True, promotion_or_rehire=False,
        )
        for index, verdict in enumerate(verdicts)
    ]))


@pytest.mark.anyio
async def test_shared_employment_batch_preserves_alias_decisions_with_one_request(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "CAREER_MATCHING_JEV_ENABLED", False)
    monkeypatch.setattr(env, "CAREER_MATCHING_MODEL", "gpt-5.6-luna")
    monkeypatch.setattr(env, "CAREER_MATCHING_FALLBACK_MODEL", "gpt-5.4-mini")
    classifier = EmploymentClassifier()
    first = employment(title="Data analyst")
    aliases = [employment(title="Analista de datos"), employment(title="Datenanalyst")]
    call = AsyncMock(return_value=batch_answer("same", "different"))
    monkeypatch.setattr(classifier.llm_service, "call_with_structured_output", call)

    verdicts = await classifier.classify_group(first, aliases)
    assert verdicts == ["same", "different"]
    assert not ("same" in verdicts and "different" not in verdicts)
    assert call.await_count == 1
    prompt = call.await_args.kwargs["prompt"]
    assert len(prompt.candidates) == 2
    assert [item.item_id for item in prompt.candidates] == [item.item_id for item in aliases]
    assert call.await_args.kwargs["max_output_tokens"] == 512

    call.reset_mock()
    call.return_value = batch_answer("same", "uncertain")
    verdicts = await classifier.classify_group(first, aliases)
    assert verdicts == ["same", "uncertain"]
    assert "same" in verdicts and "different" not in verdicts
    assert call.await_count == 1


@pytest.mark.anyio
async def test_batch_fallback_only_retries_unusable_evidence(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "CAREER_MATCHING_JEV_ENABLED", False)
    monkeypatch.setattr(env, "CAREER_MATCHING_MODEL", "gpt-5.6-luna")
    monkeypatch.setattr(env, "CAREER_MATCHING_FALLBACK_MODEL", "gpt-5.4-mini")
    classifier = EmploymentClassifier()
    first = employment(title="Data analyst")
    aliases = [employment(title="Analista de datos"), employment(title="Datenanalyst")]
    unusable = IndexedEmploymentVerdict(
        candidate_index=1,
        verdict="same", employer_supported=False, role_supported=True,
        period_supported=True, promotion_or_rehire=False,
    )
    primary = SimpleNamespace(data=EmploymentVerdictBatch(verdicts=[
        batch_answer("uncertain").data.verdicts[0], unusable,
    ]))
    call = AsyncMock(side_effect=[primary, batch_answer("different")])
    monkeypatch.setattr(classifier.llm_service, "call_with_structured_output", call)

    assert await classifier.classify_group(first, aliases) == ["uncertain", "different"]
    assert [entry.kwargs["model"] for entry in call.await_args_list] == [
        env.CAREER_MATCHING_MODEL, env.CAREER_MATCHING_FALLBACK_MODEL,
    ]
    assert len(call.await_args_list[1].kwargs["prompt"].candidates) == 1


@pytest.mark.anyio
async def test_batch_chunks_all_aliases_without_omission(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "CAREER_MATCHING_JEV_ENABLED", False)
    monkeypatch.setattr(env, "CAREER_MATCHING_MODEL", "gpt-5.6-luna")
    monkeypatch.setattr(env, "CAREER_MATCHING_FALLBACK_MODEL", "gpt-5.4-mini")
    classifier = EmploymentClassifier()
    first = employment(title="Data analyst")
    aliases = [employment(title=f"Translated role {index}") for index in range(classifier.MAX_BATCH_ALIASES + 1)]
    observed: list[list[EmploymentEvidence]] = []

    async def respond(**kwargs):
        candidates = kwargs["prompt"].candidates
        observed.append(candidates)
        return batch_answer(*(["uncertain"] * len(candidates)))

    monkeypatch.setattr(classifier.llm_service, "call_with_structured_output", respond)
    assert await classifier.classify_group(first, aliases) == ["uncertain"] * len(aliases)
    assert [item.item_id for batch in observed for item in batch] == [item.item_id for item in aliases]
    assert [len(batch) for batch in observed] == [classifier.MAX_BATCH_ALIASES, 1]


@pytest.mark.anyio
async def test_batch_keeps_deterministic_same_and_semantic_veto(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "CAREER_MATCHING_JEV_ENABLED", False)
    monkeypatch.setattr(env, "CAREER_MATCHING_MODEL", "gpt-5.6-luna")
    classifier = EmploymentClassifier()
    first = employment()
    aliases = [employment(), employment(title="Distinct role")]
    call = AsyncMock(return_value=batch_answer("different"))
    monkeypatch.setattr(classifier.llm_service, "call_with_structured_output", call)

    assert await classifier.classify_group(first, aliases) == ["same", "different"]
    assert call.await_count == 1
    assert len(call.await_args.kwargs["prompt"].candidates) == 1


@pytest.mark.anyio
async def test_batch_rejects_duplicate_indexes_and_falls_back(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(env, "CAREER_MATCHING_JEV_ENABLED", False)
    monkeypatch.setattr(env, "CAREER_MATCHING_MODEL", "gpt-5.6-luna")
    monkeypatch.setattr(env, "CAREER_MATCHING_FALLBACK_MODEL", "gpt-5.4-mini")
    classifier = EmploymentClassifier()
    first = employment()
    aliases = [employment(title="Analista"), employment(title="Datenanalyst")]
    duplicate = batch_answer("same", "different")
    duplicate.data.verdicts[1].candidate_index = 0
    call = AsyncMock(side_effect=[duplicate, batch_answer("uncertain", "different")])
    monkeypatch.setattr(classifier.llm_service, "call_with_structured_output", call)

    assert await classifier.classify_group(first, aliases) == ["uncertain", "different"]
    assert call.await_count == 2
    assert len(call.await_args_list[1].kwargs["prompt"].candidates) == 2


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
