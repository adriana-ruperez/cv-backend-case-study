from uuid import UUID

from fastapi import HTTPException
from sqlmodel import col, select

from src.career_details.models import CareerDetailsModel, PersonModel, SharedEmploymentModel
from src.career_details.views import CareerDetails
from src.cv.models.cv import CVModel
from src.cv.models.cv_item import CVItemModel
from src.cv.models.cv_section import CVSectionModel, CVSectionType
from src.db import with_database_session
from src.db.service import AsyncSession, DatabaseService
from src.utils.classes import singleton


@singleton
class CareerDetailsService:
    def __init__(self):
        self.db_service = DatabaseService()

    @with_database_session
    async def get_details(self, session: AsyncSession, cv_item_id: UUID, user_id: str) -> CareerDetails | None:
        shared_id = await self._require_shared_employment(session, cv_item_id, user_id)
        details = await self.db_service.get_first_in(
            select(CareerDetailsModel).where(CareerDetailsModel.shared_employment_id == shared_id), session
        )
        return self._map_details(details) if details else None

    @with_database_session
    async def update_details(self, session: AsyncSession, cv_item_id: UUID, request: CareerDetails, user_id: str) -> CareerDetails:
        shared_id = await self._require_shared_employment(session, cv_item_id, user_id)
        await self._lock_shared_employment(session, shared_id)
        await self._require_shared_employment(session, cv_item_id, user_id)
        details = await self.db_service.get_first_in(
            select(CareerDetailsModel).where(CareerDetailsModel.shared_employment_id == shared_id), session
        )
        if details is None:
            details = CareerDetailsModel(shared_employment_id=shared_id, **request.model_dump())
        else:
            details.annual_salary = request.annual_salary
            details.salary_currency = request.salary_currency
            details.weekly_hours = request.weekly_hours
            details.direct_reports = request.direct_reports
        session.add(details)
        await session.commit()
        return self._map_details(details)

    @with_database_session
    async def delete_details(self, session: AsyncSession, cv_item_id: UUID, user_id: str):
        shared_id = await self._require_shared_employment(session, cv_item_id, user_id)
        await self._lock_shared_employment(session, shared_id)
        await self._require_shared_employment(session, cv_item_id, user_id)
        details = await self.db_service.get_first_in(
            select(CareerDetailsModel).where(CareerDetailsModel.shared_employment_id == shared_id), session
        )
        if details is not None:
            await session.delete(details)
        await session.commit()

    async def cleanup_orphan_employments(self, session: AsyncSession, shared_ids: set[UUID]):
        for shared_id in sorted(shared_ids):
            shared = await self.db_service.get_first_in(
                select(SharedEmploymentModel).where(SharedEmploymentModel.id == shared_id).with_for_update(), session
            )
            if shared is None:
                continue
            remaining = await self.db_service.get_first_in(
                select(CVItemModel).where(CVItemModel.shared_employment_id == shared_id).limit(1), session
            )
            if remaining is None:
                await session.delete(shared)
        await session.flush()

    async def lock_shared_employments(self, session: AsyncSession, shared_ids: set[UUID], person_id: UUID):
        for shared_id in sorted(shared_ids):
            shared = await self.db_service.get_first_in(
                select(SharedEmploymentModel).where(SharedEmploymentModel.id == shared_id).with_for_update(), session
            )
            if shared is None or shared.person_id != person_id:
                raise HTTPException(status_code=409, detail="Invalid shared employment link")

    async def cleanup_orphan_person(self, session: AsyncSession, person_id: UUID):
        person = await self.db_service.get_first_in(select(PersonModel).where(PersonModel.id == person_id).with_for_update(), session)
        if person is None:
            return
        cv = await self.db_service.get_first_in(select(CVModel).where(CVModel.person_id == person_id).limit(1), session)
        employment = await self.db_service.get_first_in(
            select(SharedEmploymentModel).where(SharedEmploymentModel.person_id == person_id).limit(1), session
        )
        if cv is None and employment is None:
            await session.delete(person)

    async def _require_shared_employment(self, session: AsyncSession, cv_item_id: UUID, user_id: str) -> UUID:
        query = (
            select(CVItemModel.shared_employment_id)
            .join(CVSectionModel, col(CVItemModel.section_id) == CVSectionModel.id)
            .join(CVModel, col(CVSectionModel.cv_id) == CVModel.id)
            .join(SharedEmploymentModel, col(CVItemModel.shared_employment_id) == SharedEmploymentModel.id)
            .where(
                CVItemModel.id == cv_item_id,
                CVSectionModel.type == CVSectionType.employment,
                CVModel.user_id == user_id,
                SharedEmploymentModel.person_id == CVModel.person_id,
            )
        )
        result = await session.execute(query)
        shared_id = result.scalar_one_or_none()
        if shared_id is None:
            raise HTTPException(status_code=404, detail="Employment item not found or access denied")
        return shared_id

    async def _lock_shared_employment(self, session: AsyncSession, shared_id: UUID):
        shared = await self.db_service.get_first_in(
            select(SharedEmploymentModel).where(SharedEmploymentModel.id == shared_id).with_for_update(), session
        )
        if shared is None:
            raise HTTPException(status_code=404, detail="Employment item not found or access denied")

    def _map_details(self, details: CareerDetailsModel) -> CareerDetails:
        return CareerDetails(
            annual_salary=details.annual_salary,
            salary_currency=details.salary_currency,
            weekly_hours=details.weekly_hours,
            direct_reports=details.direct_reports,
        )
