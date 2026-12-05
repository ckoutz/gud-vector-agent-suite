"""Household tables. A member is a scheduling resource (a person or the
whole family) with how the counter display shows it."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String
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
    #: Other names texts may use for this member, comma separated (e.g. "Cameron").
    aliases: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    #: Whether events texted in "for" this member go on their own calendar
    #: (off until they use it; such events go on Family instead).
    text_events: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class HouseholdDisplayLinkRecord(Base):
    """A counter screen's read-only key. Only the key's hash is kept; a
    revoked key stops working on the screen's next refresh."""

    __tablename__ = "household_display_links"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdReminderRecord(Base):
    """A Mom Bot reminder: texted at ``due_at`` (outside quiet hours), then
    moved to its next time; a one-off ends once sent."""

    __tablename__ = "household_reminders"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: Who it's about (Murphy for his Simparica), if anyone.
    member_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    repeat: Mapped[str] = mapped_column(String(10), nullable=False)
    every: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Day of the month a monthly reminder keeps (the 31st falls on the last day).
    anchor_day: Mapped[int | None] = mapped_column(Integer)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdReminderSendRecord(Base):
    """One row per reminder and due time: the claim that it is sent once."""

    __tablename__ = "household_reminder_sends"

    reminder_id: Mapped[UUID] = mapped_column(
        ForeignKey("household_reminders.id", ondelete="CASCADE"), primary_key=True
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdLogRecord(Base):
    """Something done, logged by text ("gave Murphy his Simparica")."""

    __tablename__ = "household_logs"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    member_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="SET NULL")
    )
    reminder_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("household_reminders.id", ondelete="SET NULL")
    )
    text: Mapped[str] = mapped_column(String(240), nullable=False)
    logged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdTextConsentRecord(Base):
    """A member's answer to being texted by Mom Bot. The live row (no
    ``revoked_at``) is the current yes; a new answer revokes the old one."""

    __tablename__ = "household_text_consents"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    member_id: Mapped[UUID] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE"), nullable=False
    )
    phone: Mapped[str] = mapped_column(String(20), nullable=False)
    #: How the yes was given (e.g. "setup by Cameron", "text").
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    consented_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdChoreRecord(Base):
    """A to-do on a person's sticky. Crossed off on the counter screen (by a
    display link) or by text; it leaves the board at the next local midnight."""

    __tablename__ = "household_chores"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    member_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="SET NULL")
    )
    text: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Who crossed it off: a display link's label, or "text".
    done_by: Mapped[str | None] = mapped_column(String(80))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdSettingsRecord(Base):
    """One row per household: where home is (for the weather)."""

    __tablename__ = "household_settings"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    place: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
