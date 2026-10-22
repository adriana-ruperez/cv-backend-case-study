from dataclasses import dataclass
from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


@dataclass(frozen=True)
class PersonEvidence:
    first_name: str | None
    last_name: str | None
    email: str | None
    phone: str | None
    date_of_birth: date | None


@dataclass(frozen=True)
class EmploymentEvidence:
    item_id: UUID
    employer: str | None
    title: str | None
    city: str | None
    description: str | None
    start_year: int | None
    start_month: int | None
    end_year: int | None
    end_month: int | None


class EmploymentVerdict(BaseModel):
    verdict: Literal["same", "different", "uncertain"]
    employer_supported: bool
    role_supported: bool
    period_supported: bool
    promotion_or_rehire: bool


class IndexedEmploymentVerdict(EmploymentVerdict):
    candidate_index: int


class EmploymentVerdictBatch(BaseModel):
    verdicts: list[IndexedEmploymentVerdict]


@dataclass
class CareerMatchPlan:
    person_id: UUID
    merge_person_ids: set[UUID]
    employment_links: dict[UUID, UUID]
    unchanged_item_ids: set[UUID]
    account_revisions: dict[UUID, tuple[object, ...]]
    ambiguous_people: bool = False


@dataclass
class CareerMatchResult:
    people_joined: int = 0
    employments_joined: int = 0
    ambiguous: int = 0
    detail_conflicts: int = 0
