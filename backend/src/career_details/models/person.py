import uuid
from typing import ClassVar

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


class PersonModel(SQLModel, table=True):
    """Account-scoped identity for a person represented by one or more CVs."""

    __tablename__: ClassVar[str] = "people"
    __table_args__ = (UniqueConstraint("id", "user_id", name="uq_people_id_user_id"),)

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: str = Field(index=True)
