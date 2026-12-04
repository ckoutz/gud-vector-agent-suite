"""Household tables. A member is a scheduling resource (a person or the
whole family) with how the counter display shows it."""

from uuid import UUID

from sqlalchemy import Boolean, ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column

from gvas.infrastructure.models import Base


class HouseholdMemberRecord(Base):
    __tablename__ = "household_members"

    resource_id: Mapped[UUID] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE"), primary_key=True
    )
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: The whole family (no column of its own; its blocks show on everyone).
    is_group: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: Column order on Day by person.
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Vacation rings nest outer to inner by rank; work rings sit inside them.
    ring_rank: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Whether "Working ..." all-day events are work blocks for this member.
    work_blocks: Mapped[bool] = mapped_column(Boolean, nullable=False)
