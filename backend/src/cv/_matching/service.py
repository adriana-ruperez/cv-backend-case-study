import asyncio
import logging
from dataclasses import replace
from typing import Literal
from uuid import UUID, uuid4

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)
from sqlmodel import col, select

from src.career_details.models import CareerDetailsModel, PersonModel, SharedEmploymentModel
from src.career_details.service import CareerDetailsService
from src.cv._matching._jev.service import JevEmploymentClassifier
from src.cv._matching.prompts import EmploymentMatchingBatchPrompt, EmploymentMatchingPrompt
from src.cv._matching.utils import clear_period_separation, exact_employment_match, normalized_text, people_match
from src.cv._matching.views import CareerMatchPlan, CareerMatchResult, EmploymentEvidence, EmploymentVerdict, PersonEvidence
from src.cv.models.cv import CVModel
from src.cv.models.cv_item import CVItemModel
from src.cv.models.cv_section import CVSectionModel, CVSectionType
from src.db import selectinload, with_database_session
from src.db.service import AsyncSession, DatabaseService
from src.llm.service import LLMService
from src.utils.settings import env

logger = logging.getLogger(__name__)


class EmploymentClassifier:
    MAX_BATCH_ALIASES = 6

    def __init__(self):
        self.llm_service = LLMService()
        self.jev_service = JevEmploymentClassifier() if env.CAREER_MATCHING_JEV_ENABLED else None

    async def classify(self, first: EmploymentEvidence, second: EmploymentEvidence) -> Literal["same", "different", "uncertain"]:
        if clear_period_separation(first, second):
            return "different"
        if exact_employment_match(first, second):
            return "same"

        first = self._bounded(first)
        second = self._bounded(second)
        if self.jev_service is not None:
            try:
                async with asyncio.timeout(22):
                    verdict = await self.jev_service.classify(first, second)
                    if verdict != "uncertain":
                        return verdict
                    return await self._classify_openai(first, second)
            except TimeoutError:
                logger.warning("Combined employment classification timed out")
                return "uncertain"
        return await self._classify_openai(first, second)

    async def classify_group(
        self, first: EmploymentEvidence, aliases: list[EmploymentEvidence]
    ) -> list[Literal["same", "different", "uncertain"]]:
        if self.jev_service is not None or len(aliases) == 1:
            return [await self.classify(first, alias) for alias in aliases]

        verdicts: list[Literal["same", "different", "uncertain"]] = ["uncertain"] * len(aliases)
        pending: list[int] = []
        for index, alias in enumerate(aliases):
            if clear_period_separation(first, alias):
                verdicts[index] = "different"
            elif exact_employment_match(first, alias):
                verdicts[index] = "same"
            else:
                pending.append(index)

        for offset in range(0, len(pending), self.MAX_BATCH_ALIASES):
            chunk = pending[offset:offset + self.MAX_BATCH_ALIASES]
            resolved = await self._classify_openai_batch(first, [aliases[index] for index in chunk])
            for index, verdict in zip(chunk, resolved, strict=True):
                verdicts[index] = verdict
        return verdicts

    async def _classify_openai_batch(
        self, first: EmploymentEvidence, aliases: list[EmploymentEvidence]
    ) -> list[Literal["same", "different", "uncertain"]]:
        verdicts: list[Literal["same", "different", "uncertain"]] = ["uncertain"] * len(aliases)
        pending = list(range(len(aliases)))
        models = (env.CAREER_MATCHING_MODEL.strip(), env.CAREER_MATCHING_FALLBACK_MODEL.strip())
        try:
            async with asyncio.timeout(20):
                for model in models:
                    if not model or not pending:
                        continue
                    try:
                        result = await self.llm_service.call_with_structured_output(
                            model=model,
                            prompt=EmploymentMatchingBatchPrompt(
                                self._bounded(first), [self._bounded(aliases[index]) for index in pending]
                            ),
                            max_output_tokens=256 * len(pending),
                            reasoning_effort=None,
                            timeout=20,
                            sdk_max_retries=0,
                            service_max_retries=0,
                            metadata={"prompt": "career_employment_matching"},
                        )
                        answers = result.data.verdicts
                        indexes = sorted(answer.candidate_index for answer in answers)
                        if len(answers) != len(pending) or indexes != list(range(len(pending))):
                            logger.warning("Employment classification returned an unusable batch")
                            continue
                        unresolved: list[int] = []
                        for answer in answers:
                            index = pending[answer.candidate_index]
                            verdict = self._usable_verdict(answer)
                            if verdict is None:
                                unresolved.append(index)
                            else:
                                verdicts[index] = verdict
                        pending = unresolved
                    except AuthenticationError:
                        logger.warning("Employment classification authentication failed")
                        break
                    except RateLimitError as error:
                        if self._billing_error(error):
                            logger.warning("Employment classification billing limit reached")
                            break
                        logger.warning("Employment classification rate limited")
                    except (APIConnectionError, APITimeoutError, NotFoundError, PermissionDeniedError):
                        logger.warning("Employment classification model or connection unavailable")
                    except BadRequestError as error:
                        if not self._unsupported_structured_output(error):
                            logger.warning("Employment classification request was rejected")
                            break
                        logger.warning("Employment classification structured output unavailable")
                    except APIStatusError as error:
                        if error.status_code < 500:
                            logger.warning("Employment classification request failed")
                            break
                        logger.warning("Employment classification server unavailable")
                    except Exception:
                        logger.warning("Employment classification returned unusable output")
        except TimeoutError:
            logger.warning("Employment classification timed out")
        return verdicts

    async def _classify_openai(
        self, first: EmploymentEvidence, second: EmploymentEvidence
    ) -> Literal["same", "different", "uncertain"]:
        models = (env.CAREER_MATCHING_MODEL.strip(), env.CAREER_MATCHING_FALLBACK_MODEL.strip())
        if not any(models):
            return "uncertain"

        try:
            async with asyncio.timeout(20):
                for index, model in enumerate(models):
                    if not model:
                        continue
                    try:
                        result = await self.llm_service.call_with_structured_output(
                            model=model,
                            prompt=EmploymentMatchingPrompt(first, second),
                            max_output_tokens=256,
                            reasoning_effort=None,
                            timeout=20,
                            sdk_max_retries=0,
                            service_max_retries=0,
                            metadata={"prompt": "career_employment_matching"},
                        )
                        verdict = self._usable_verdict(result.data)
                        if verdict is not None:
                            return verdict
                    except AuthenticationError:
                        logger.warning("Employment classification authentication failed")
                        return "uncertain"
                    except RateLimitError as error:
                        if self._billing_error(error):
                            logger.warning("Employment classification billing limit reached")
                            return "uncertain"
                        logger.warning("Employment classification rate limited")
                    except (APIConnectionError, APITimeoutError, NotFoundError, PermissionDeniedError):
                        logger.warning("Employment classification model or connection unavailable")
                    except BadRequestError as error:
                        if not self._unsupported_structured_output(error):
                            logger.warning("Employment classification request was rejected")
                            return "uncertain"
                        logger.warning("Employment classification structured output unavailable")
                    except APIStatusError as error:
                        if error.status_code < 500:
                            logger.warning("Employment classification request failed")
                            return "uncertain"
                        logger.warning("Employment classification server unavailable")
                    except Exception:
                        logger.warning("Employment classification returned unusable output")
                    if index == 1:
                        break
        except TimeoutError:
            logger.warning("Employment classification timed out")
        return "uncertain"

    def _bounded(self, item: EmploymentEvidence) -> EmploymentEvidence:
        return replace(
            item,
            employer=(item.employer or "")[:200],
            title=(item.title or "")[:200],
            city=(item.city or "")[:100],
            description=(item.description or "")[:500],
        )

    def _usable_verdict(self, value: EmploymentVerdict) -> Literal["same", "different", "uncertain"] | None:
        if value.verdict == "same":
            if all((value.employer_supported, value.role_supported, value.period_supported)) and not value.promotion_or_rehire:
                return "same"
            return None
        if value.verdict == "different":
            if value.promotion_or_rehire or not all((value.employer_supported, value.role_supported, value.period_supported)):
                return "different"
            return None
        return "uncertain"

    def _billing_error(self, error: RateLimitError) -> bool:
        return getattr(error, "code", None) == "insufficient_quota" or "insufficient_quota" in str(error)

    def _unsupported_structured_output(self, error: BadRequestError) -> bool:
        message = str(error).casefold()
        return any(token in message for token in ("structured", "response_format", "text.format", "json_schema"))


class CareerIdentityService:
    def __init__(self):
        self.db_service = DatabaseService()
        self.details_service = CareerDetailsService()
        self.classifier = EmploymentClassifier()

    def _person(self, cv: CVModel) -> PersonEvidence:
        return PersonEvidence(cv.first_name, cv.last_name, cv.email, cv.phone, cv.date_of_birth)

    def _employments(self, cv: CVModel) -> list[CVItemModel]:
        return [item for section in cv.sections if section.type == CVSectionType.employment for item in section.items]

    def _employment(self, item: CVItemModel) -> EmploymentEvidence:
        return EmploymentEvidence(
            item.id, item.organization, item.title, item.city, item.description,
            item.start_year, item.start_month, item.end_year, item.end_month,
        )

    async def _account_cvs(self, session: AsyncSession, user_id: str, refresh: bool = False) -> list[CVModel]:
        result = await session.execute(
            select(CVModel)
            .where(CVModel.user_id == user_id)
            .order_by(col(CVModel.id))
            .options(selectinload(CVModel.sections).selectinload(CVSectionModel.items))
            .execution_options(populate_existing=refresh)
        )
        return list(result.scalars().all())

    def _revision(self, cv: CVModel) -> tuple[object, ...]:
        entries = tuple(
            sorted(
                ((self._employment(item), item.shared_employment_id) for item in self._employments(cv)),
                key=lambda pair: pair[0].item_id,
            )
        )
        return cv.updated_at, cv.person_id, self._person(cv), entries

    def identity_fields_changed(self, previous: CVModel, proposed: CVModel) -> bool:
        if self._person(previous) != self._person(proposed):
            return True
        old = {item.id: self._employment(item) for item in self._employments(previous)}
        new = {item.id: self._employment(item) for item in self._employments(proposed)}
        return old != new

    async def plan(
        self, session: AsyncSession, proposed: CVModel, previous: CVModel | None = None, force_reconcile: bool = False
    ) -> CareerMatchPlan:
        account = await self._account_cvs(session, proposed.user_id)
        others = [cv for cv in account if cv.id != proposed.id]
        groups: dict[UUID, list[CVModel]] = {}
        for cv in others:
            groups.setdefault(cv.person_id, []).append(cv)
        person = self._person(proposed)
        qualified = {
            person_id: cvs
            for person_id, cvs in groups.items()
            if not any(person.date_of_birth and cv.date_of_birth and person.date_of_birth != cv.date_of_birth for cv in cvs)
            and any(people_match(person, self._person(cv)) for cv in cvs)
        }
        ambiguous = len(qualified) > 1
        if ambiguous:
            source_group = qualified.get(previous.person_id) if previous is not None else None
            qualified = {previous.person_id: source_group} if previous is not None and source_group is not None else {}

        source_id = previous.person_id if previous else proposed.person_id
        source_has_aliases = bool(groups.get(source_id))
        can_merge_source = previous is not None and (not source_has_aliases or source_id in qualified)
        person_ids = set(qualified)
        if can_merge_source:
            person_ids.add(source_id)
        if person_ids:
            target_person = min(person_ids)
        elif previous is not None and source_has_aliases:
            target_person = uuid4()
        else:
            target_person = source_id

        links: dict[UUID, UUID] = {}
        unchanged: set[UUID] = set()
        previous_items = {item.id: self._employment(item) for item in self._employments(previous)} if previous else {}
        previous_links = {item.id: item.shared_employment_id for item in self._employments(previous)} if previous else {}
        person_changed = previous is not None and self._person(previous) != person
        candidates: dict[UUID, list[EmploymentEvidence]] = {}
        for person_id, cvs in qualified.items():
            for cv in cvs:
                for item in self._employments(cv):
                    if item.shared_employment_id is not None:
                        candidates.setdefault(item.shared_employment_id, []).append(self._employment(item))

        for item in self._employments(proposed):
            evidence = self._employment(item)
            if not force_reconcile and previous_items.get(item.id) == evidence and not person_changed and previous_links.get(item.id):
                unchanged.add(item.id)
                continue
            if len(candidates) > 5:
                continue
            supported: list[UUID] = []
            current_alias_verdicts: list[Literal["same", "different", "uncertain"]] = []
            for shared_id, aliases in candidates.items():
                if any(clear_period_separation(evidence, alias) for alias in aliases):
                    continue
                verdicts = await self.classifier.classify_group(evidence, aliases)
                if shared_id == previous_links.get(item.id):
                    current_alias_verdicts = verdicts
                if "same" in verdicts and "different" not in verdicts:
                    supported.append(shared_id)
            if len(supported) == 1:
                links[item.id] = supported[0]
            elif not supported and current_alias_verdicts and "different" not in current_alias_verdicts:
                previous_id = previous_links.get(item.id)
                old_aliases = candidates.get(previous_id) if previous_id is not None else None
                if old_aliases and all(
                    normalized_text(evidence.employer)
                    and normalized_text(evidence.employer) == normalized_text(alias.employer)
                    and not clear_period_separation(evidence, alias)
                    for alias in old_aliases
                ):
                    unchanged.add(item.id)

        return CareerMatchPlan(
            person_id=target_person,
            merge_person_ids=person_ids,
            employment_links=links,
            unchanged_item_ids=unchanged,
            account_revisions={cv.id: self._revision(cv) for cv in account},
            ambiguous_people=ambiguous,
        )

    async def lock_account(self, session: AsyncSession, user_id: str, plan: CareerMatchPlan) -> bool:
        cvs = await self._account_cvs(session, user_id)
        for cv in cvs:
            await session.execute(
                select(CVModel.id).where(CVModel.id == cv.id).with_for_update()
            )
        shared_ids = {
            item.shared_employment_id for cv in cvs for item in self._employments(cv) if item.shared_employment_id is not None
        }
        for shared_id in sorted(shared_ids):
            await session.execute(select(SharedEmploymentModel).where(SharedEmploymentModel.id == shared_id).with_for_update())
        person_ids = {cv.person_id for cv in cvs}
        for person_id in sorted(person_ids):
            await session.execute(select(PersonModel).where(PersonModel.id == person_id).with_for_update())
        current = await self._account_cvs(session, user_id, refresh=True)
        return plan.account_revisions == {cv.id: self._revision(cv) for cv in current}

    async def apply_new(self, session: AsyncSession, model: CVModel, plan: CareerMatchPlan):
        valid = await self.lock_account(session, model.user_id, plan)
        if not valid:
            plan = CareerMatchPlan(model.person_id, set(), {}, set(), {})
        if plan.merge_person_ids:
            await self._merge_people(session, plan.merge_person_ids, plan.person_id)
        model.person_id = plan.person_id
        if not plan.merge_person_ids and plan.person_id == model.id:
            session.add(PersonModel(id=model.person_id, user_id=model.user_id))
        for item in self._employments(model):
            target = plan.employment_links.get(item.id)
            if target is not None:
                item.shared_employment_id = target
            else:
                assert item.shared_employment_id is not None
                session.add(SharedEmploymentModel(id=item.shared_employment_id, person_id=model.person_id))
        session.add(model)

    async def apply_existing(
        self, session: AsyncSession, model: CVModel, original_person_id: UUID, plan: CareerMatchPlan
    ) -> CareerMatchResult:
        result = CareerMatchResult(ambiguous=int(plan.ambiguous_people))
        if plan.merge_person_ids:
            result.people_joined = await self._merge_people(session, plan.merge_person_ids, plan.person_id)
        elif plan.person_id != original_person_id:
            session.add(PersonModel(id=plan.person_id, user_id=model.user_id))
            await session.flush()
        model.person_id = plan.person_id
        await session.flush()

        obsolete_ids: set[UUID] = set()
        for item in self._employments(model):
            old_id = item.shared_employment_id
            if old_id is None:
                continue
            if item.id in plan.unchanged_item_ids and plan.person_id == original_person_id:
                continue
            target = plan.employment_links.get(item.id)
            if target == old_id:
                shared = await session.get(SharedEmploymentModel, old_id)
                if shared is not None:
                    shared.person_id = plan.person_id
                continue
            aliases = await self._linked_item_count(session, old_id)
            if target is not None:
                if aliases > 1 and original_person_id != plan.person_id and original_person_id not in plan.merge_person_ids:
                    item.shared_employment_id = target
                    result.employments_joined += 1
                    continue
                merged, conflict = await self._join_employments(session, old_id, target)
                if conflict:
                    result.detail_conflicts += 1
                    if aliases > 1 and plan.person_id != original_person_id:
                        new_id = uuid4()
                        session.add(SharedEmploymentModel(id=new_id, person_id=plan.person_id))
                        item.shared_employment_id = new_id
                        obsolete_ids.add(old_id)
                    else:
                        shared = await session.get(SharedEmploymentModel, old_id)
                        if shared is not None:
                            shared.person_id = plan.person_id
                    continue
                item.shared_employment_id = merged
                shared = await session.get(SharedEmploymentModel, merged)
                if shared is not None:
                    shared.person_id = plan.person_id
                obsolete_ids.add(old_id if merged != old_id else target)
                result.employments_joined += 1
            elif plan.person_id != original_person_id or item.id not in plan.unchanged_item_ids:
                if aliases > 1:
                    new_id = uuid4()
                    session.add(SharedEmploymentModel(id=new_id, person_id=plan.person_id))
                    item.shared_employment_id = new_id
                    obsolete_ids.add(old_id)
                else:
                    shared = await session.get(SharedEmploymentModel, old_id)
                    if shared is not None:
                        shared.person_id = plan.person_id
        await session.flush()
        await self.details_service.cleanup_orphan_employments(session, obsolete_ids)
        if original_person_id != plan.person_id:
            await self.details_service.cleanup_orphan_person(session, original_person_id)
        return result

    async def _linked_item_count(self, session: AsyncSession, shared_id: UUID) -> int:
        rows = await session.execute(select(CVItemModel.id).where(CVItemModel.shared_employment_id == shared_id))
        return len(rows.all())

    async def _merge_people(self, session: AsyncSession, ids: set[UUID], target: UUID) -> int:
        losers = ids - {target}
        if not losers:
            return 0
        for old_id in sorted(losers):
            cvs = await session.execute(select(CVModel).where(CVModel.person_id == old_id))
            for cv in cvs.scalars():
                cv.person_id = target
            employments = await session.execute(select(SharedEmploymentModel).where(SharedEmploymentModel.person_id == old_id))
            for shared in employments.scalars():
                shared.person_id = target
        await session.flush()
        for old_id in sorted(losers):
            await self.details_service.cleanup_orphan_person(session, old_id)
        return len(losers)

    async def _join_employments(self, session: AsyncSession, old_id: UUID, target_id: UUID) -> tuple[UUID, bool]:
        old_details = await session.get(CareerDetailsModel, old_id)
        target_details = await session.get(CareerDetailsModel, target_id)
        if old_details and target_details:
            fields = ("annual_salary", "salary_currency", "weekly_hours", "direct_reports")
            if any(getattr(old_details, field) != getattr(target_details, field) for field in fields):
                return old_id, True
        if old_details and not target_details:
            canonical = old_id
        elif target_details and not old_details:
            canonical = target_id
        else:
            canonical = min(old_id, target_id)
        redundant = target_id if canonical == old_id else old_id
        redundant_details = await session.get(CareerDetailsModel, redundant)
        canonical_details = await session.get(CareerDetailsModel, canonical)
        if redundant_details and canonical_details:
            await session.delete(redundant_details)
        elif redundant_details:
            redundant_details.shared_employment_id = canonical
        rows = await session.execute(select(CVItemModel).where(CVItemModel.shared_employment_id == redundant))
        for item in rows.scalars():
            item.shared_employment_id = canonical
        await session.flush()
        shared = await session.get(SharedEmploymentModel, redundant)
        if shared is not None:
            await session.delete(shared)
        return canonical, False

    @with_database_session
    async def reconcile_one(self, session: AsyncSession, cv_id: UUID, user_id: str) -> CareerMatchResult:
        existing = await self.db_service.get_first_in(
            select(CVModel)
            .where(CVModel.id == cv_id, CVModel.user_id == user_id)
            .options(selectinload(CVModel.sections).selectinload(CVSectionModel.items)),
            session,
        )
        if existing is None:
            return CareerMatchResult()
        plan = await self.plan(session, existing, existing, force_reconcile=True)
        if not await self.lock_account(session, user_id, plan):
            return CareerMatchResult(ambiguous=1)
        result = await self.apply_existing(session, existing, existing.person_id, plan)
        await session.commit()
        return result
