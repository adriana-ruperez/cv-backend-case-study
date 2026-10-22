import uuid
from typing import ClassVar

from sqlmodel import Field, SQLModel


class SharedEmploymentModel(SQLModel, table=True):
    """One employment belonging to a person and referenced by CV entries."""

    __tablename__: ClassVar[str] = "shared_employments"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    person_id: uuid.UUID = Field(foreign_key="people.id", index=True)
