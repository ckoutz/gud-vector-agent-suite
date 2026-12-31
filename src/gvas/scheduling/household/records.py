"""Household tables. A member is a scheduling resource (a person or the
whole family) with how the counter display shows it."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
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
    #: Whether chores and to-dos may go to this member (off for a pet).
    does_chores: Mapped[bool] = mapped_column(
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
    #: Who it's about (the dog, for his heartworm pill), if anyone.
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
    #: The one person it is kept to ("just for me"); None when shared.
    private_to: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE")
    )
    #: Its next time counts from each time it's logged done (a month after the
    #: last dose), as the person said.
    follows_log: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )


class HouseholdReminderSendRecord(Base):
    """One row per reminder and due time: the claim that it is sent once."""

    __tablename__ = "household_reminder_sends"

    reminder_id: Mapped[UUID] = mapped_column(
        ForeignKey("household_reminders.id", ondelete="CASCADE"), primary_key=True
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdLogRecord(Base):
    """Something done, logged by text ("gave the dog his heartworm pill")."""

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
    #: The reminder's next time before this log moved it (undo puts it back).
    due_was: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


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
    #: The display link that added it on the counter screen; None when texted.
    added_by: Mapped[str | None] = mapped_column(String(80))
    removed_by: Mapped[str | None] = mapped_column(String(80))
    #: When its person was told by text (or found to have no phone with a yes).
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The day it is due (an invitation's RSVP date); None for an undated to-do.
    due_on: Mapped[date | None] = mapped_column(Date)
    #: The one person it is kept to ("just for me"); None when shared.
    private_to: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE")
    )


class HouseholdChoreRuleRecord(Base):
    """A recurring chore for the side column: on some weekdays, given to one
    person by a rule (fixed, first person home, or taking turns)."""

    __tablename__ = "household_chore_rules"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    text: Mapped[str] = mapped_column(String(120), nullable=False)
    #: "fixed", "home" (first person in order who is home) or "turns".
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    #: Member ids in order, comma separated.
    people: Mapped[str] = mapped_column(String(400), nullable=False)
    #: Bit 0 is Monday ... bit 6 is Sunday.
    weekdays: Mapped[int] = mapped_column(Integer, nullable=False)
    #: For "turns": index into ``people`` of whose turn is next.
    turn: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    #: Instead of weekdays (then 0): the day before each stretch of this status starts.
    before_tag_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("household_status_tags.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdChoreDayRecord(Base):
    """Who has a recurring chore on one day. Made the first time that day is
    read and then left alone, so a late calendar change doesn't move it."""

    __tablename__ = "household_chore_days"
    __table_args__ = (UniqueConstraint("rule_id", "day"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    rule_id: Mapped[UUID] = mapped_column(
        ForeignKey("household_chore_rules.id", ondelete="CASCADE"), nullable=False
    )
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    member_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="SET NULL")
    )
    #: Why it went to this person, e.g. "Cam is working".
    note: Mapped[str] = mapped_column(String(80), nullable=False, default="", server_default="")
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    done_by: Mapped[str | None] = mapped_column(String(80))


class HouseholdSettingsRecord(Base):
    """One row per household: where home is (for the weather)."""

    __tablename__ = "household_settings"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    place: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    #: Whether Oma asks YES before small changes (a shopping line, a to-do...).
    ask_yes: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    #: Whether Oma texts the morning summary and her own nudges (On unless turned off).
    morning_texts: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    #: Whether Oma picks house jobs each week (On unless turned off).
    house_on: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    #: The weekday the weekly house text goes out (Monday 0 ... Sunday 6).
    house_day: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default=text("5")
    )
    #: The last weekly house text: {"sent": "YYYY-MM-DD", "items": [{"n", "key",
    #: "kind"}]}; null until the first one is sent.
    house_week: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql")
    )
    #: What Cam told Oma about the house (zip, kind, age, appliances, DIY
    #: comfort...); null until he says. See ``house.HouseProfile``.
    house_profile: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql")
    )
    #: The household's own house list (see ``house_list.house_list_of``); null
    #: until it's loaded.
    house_list: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql")
    )
    #: The household's own words for Oma's instructions (see
    #: ``words.kept_words_of``); null until they're loaded.
    oma_words: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql")
    )
    #: Ours' category tabs in order; null for the starting ones.
    sticker_categories: Mapped[list[str] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql")
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdDisplayEventRecord(Base):
    """An event the counter screen added to Google. The screen may only add;
    it may take back just this event, within a few minutes."""

    __tablename__ = "household_display_events"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: Whose calendar; None for the Family calendar.
    member_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Local start: "YYYY-MM-DD" for all day, else "YYYY-MM-DDTHH:MM".
    starts: Mapped[str] = mapped_column(String(20), nullable=False)
    ends: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: The display link's label.
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdDisplayEventChangeRecord(Base):
    """An event the counter screen changed or deleted in Google, kept with
    the display link and the time."""

    __tablename__ = "household_display_event_changes"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    member_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="SET NULL")
    )
    #: The event's id on its Google calendar.
    external_id: Mapped[str] = mapped_column(String(1024), nullable=False)
    #: "edit" or "delete".
    action: Mapped[str] = mapped_column(String(10), nullable=False)
    #: The title before the change.
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: The display link's label.
    changed_by: Mapped[str] = mapped_column(String(80), nullable=False)


class HouseholdPictureRecord(Base):
    """A picture texted to the household number, pinned on the cork board.
    ``state``: new (not read yet), ask (an invitation waiting for Cam to say
    Pinboard, calendar or both; not shown), board, shelf, or back (the back of
    the card ``back_of``, shown only with it). Bytes live in object storage;
    after ``deleted_at`` + 24 hours they are deleted and ``purged_at`` is set."""

    __tablename__ = "household_pictures"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    member_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="SET NULL")
    )
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False, default="photo")
    title: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    note: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    media_type: Mapped[str] = mapped_column(String(40), nullable=False)
    has_image: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    height: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Cut to the paper's own corners, so it's pinned up without a photo frame.
    paper: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    event_day: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    shelved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pinned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Put back on the board from the shelf by hand: it counts as new there.
    boarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[str | None] = mapped_column(String(80))
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    back_of: Mapped[UUID | None] = mapped_column(
        ForeignKey("household_pictures.id", ondelete="CASCADE"), index=True
    )
    #: While asking: how the question names it ("Maya's party, Sat Dec 19, 2 to 4 PM").
    ask_said: Mapped[str | None] = mapped_column(String(200))
    #: While asking: the add-an-event request for the calendar answer.
    ask_event: Mapped[str | None] = mapped_column(Text)
    #: The one re-ask the next morning (or an answer of neither): no more asking.
    asked_again_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdApprovalDeviceRecord(Base):
    """A member's own phone, paired once with a code, that approves their
    private requests. Only the key's hash is kept; revoking it is final."""

    __tablename__ = "household_approval_devices"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    member_id: Mapped[UUID] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The phone's Web Push subscription, once it allowed notifications.
    push_endpoint: Mapped[str | None] = mapped_column(String(1000))
    push_p256dh: Mapped[str | None] = mapped_column(String(200))
    push_auth: Mapped[str | None] = mapped_column(String(100))


class HouseholdApprovalRecord(Base):
    """A private request waiting for its member: approved by tapping the
    number the requester shows (or texting YES and the number), else denied
    or expired."""

    __tablename__ = "household_approvals"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    member_id: Mapped[UUID] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: What is asked, in a few words; never the private thing itself.
    what: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Where the request came from ("text", "counter screen").
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The three numbers the phone offers, comma separated, one of them ``number``.
    choices: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: "approved" or "denied".
    outcome: Mapped[str | None] = mapped_column(String(10))
    #: The phone's label, or "text".
    decided_by: Mapped[str | None] = mapped_column(String(80))


class HouseholdStatusTagRecord(Base):
    """A status the screen shows as a ring and a see-through fill on a
    person's day, from an all-day event whose title starts with ``trigger``."""

    __tablename__ = "household_status_tags"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    trigger: Mapped[str] = mapped_column(String(40), nullable=False)
    #: Whose calendar it reads; None reads everyone's.
    member_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE")
    )
    color: Mapped[str] = mapped_column(String(7), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: Not home for chores ("whoever is home" skips them).
    away: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: Outer (0) to inner.
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdScreenSettingsRecord(Base):
    """How one counter screen looks and sounds, saved for its display link."""

    __tablename__ = "household_screen_settings"

    link_id: Mapped[UUID] = mapped_column(
        ForeignKey("household_display_links.id", ondelete="CASCADE"), primary_key=True
    )
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    values: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdBoardLayoutRecord(Base):
    """Where cards and stickies sit on the cork board, shared by every screen."""

    __tablename__ = "household_board_layouts"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    #: JSON: item key -> [left, top, width, height], fractions of the board.
    boxes: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdScreenChangeRecord(Base):
    """A settings change made on a counter screen, for the record."""

    __tablename__ = "household_screen_changes"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    link_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("household_display_links.id", ondelete="SET NULL")
    )
    #: The display link's label.
    by: Mapped[str] = mapped_column(String(80), nullable=False)
    what: Mapped[str] = mapped_column(String(240), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdTimerRecord(Base):
    """A kitchen timer; the server keeps its end time so a reload keeps it."""

    __tablename__ = "household_timers"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(40), nullable=False)
    seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: The screen's name or "Text from Cam".
    started_by: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Set when someone stops it (before or after it rings).
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HouseholdTimerTextRecord(Base):
    """A person a kitchen timer texts when it ends; ``outcome`` is set once,
    before the text goes out, so it is never sent twice."""

    __tablename__ = "household_timer_texts"
    __table_args__ = (Index("ix_household_timer_texts_member_at", "member_id", "at"),)

    timer_id: Mapped[UUID] = mapped_column(
        ForeignKey("household_timers.id", ondelete="CASCADE"), primary_key=True
    )
    member_id: Mapped[UUID] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE"), primary_key=True
    )
    #: "sent", "failed", "late", "capped" or "not allowed"; None until it ends.
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HouseholdGroceryItemRecord(Base):
    """One line on the household's shared grocery list."""

    __tablename__ = "household_grocery_items"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    text: Mapped[str] = mapped_column(String(80), nullable=False)
    #: The screen's name or "Text".
    added_by: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Set by "Clear checked"; the line is gone from the list.
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HouseholdFlightRecord(Base):
    """The flight Cam is on today, set by a text (after YES) or typed on the screen."""

    __tablename__ = "household_flights"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: Radio callsign as flown, like EJA917 (NetJets) or a tail number.
    callsign: Mapped[str] = mapped_column(String(10), nullable=False)
    #: The household's local day it's for; it drops off the next day.
    day: Mapped[date] = mapped_column(Date, nullable=False)
    #: The plane's ICAO hex once OpenSky has seen it, so later looks are cheap.
    icao24: Mapped[str | None] = mapped_column(String(6), nullable=True)
    #: FlightAware's route for it (JSON), fetched on the first tap of the plane.
    route: Mapped[str | None] = mapped_column(Text, nullable=True)
    set_by: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HouseholdAirportRecord(Base):
    """An airport's place, looked up from FlightAware once and kept."""

    __tablename__ = "household_airports"

    code: Mapped[str] = mapped_column(String(8), primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    city: Mapped[str] = mapped_column(String(120), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)


class HouseholdFlightAwareUsageRecord(Base):
    """FlightAware lookups made in a UTC month (YYYY-MM), for the hard cap."""

    __tablename__ = "household_flightaware_usage"

    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    lookups: Mapped[int] = mapped_column(Integer, nullable=False)


class HouseholdHiddenLegRecord(Base):
    """A next leg of Cam's plane taken off the plane panel; it never comes back."""

    __tablename__ = "household_hidden_legs"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    leg_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    hidden_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdNudgeRecord(Base):
    """A text Oma started herself, claimed once by ``key``; ``counts`` rows
    are the ones held to the daily cap (an event marker doesn't count)."""

    __tablename__ = "household_nudges"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    counts: Mapped[bool] = mapped_column(Boolean, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdDinnerPrefsRecord(Base):
    """One person's food notes for Oma's dinner ideas."""

    __tablename__ = "household_dinner_prefs"

    member_id: Mapped[UUID] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE"), primary_key=True
    )
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False
    )
    diet: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    dislikes: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    favourites: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=45, server_default="45")


class HouseholdDinnerSettingsRecord(Base):
    __tablename__ = "household_dinner_settings"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    #: JSON: weekday 0 (Monday) to 6 -> member id, for who cooks.
    cooks: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    staples: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")


class HouseholdDinnerRoundRecord(Base):
    """One round of three dinner ideas for a day (at most two a day)."""

    __tablename__ = "household_dinner_rounds"
    __table_args__ = (UniqueConstraint("business_id", "day", "round"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    options: Mapped[str] = mapped_column(Text, nullable=False)
    votes: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    winner: Mapped[int | None] = mapped_column(Integer)
    said: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdStickerRecord(Base):
    """A sticker the household texted in (a cut-out picture), kept in the
    tray's Ours tab so it can go up again. Bytes live in object storage under
    its id ("original" as sent, "sticker" the transparent PNG); a removed one
    keeps its bytes, so copies still on the board keep showing."""

    __tablename__ = "household_my_stickers"
    __table_args__ = (UniqueConstraint("business_id", "digest"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: The cut-out's look, so the same picture texted twice is kept once.
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    #: Its Ours tab ("" until it has one: shown under Other).
    category: Mapped[str] = mapped_column(String(40), nullable=False, default="", server_default="")
    #: Who texted it in; kept, never shown.
    added_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="SET NULL")
    )
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdYearlyRecord(Base):
    """A birthday, anniversary or other yearly date Oma added (its Google
    event is ``event_id``), so the counter screen shows it in its own look
    instead of as an event. A private one (a surprise) is never shown."""

    __tablename__ = "household_yearly"

    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    day: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The year it began (born, married), when known.
    since: Mapped[int | None] = mapped_column(Integer)
    private: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: The sticker its label shows; None is the cake (birthday) or heart (anniversary).
    sticker: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdDayStickerRecord(Base):
    """A sticker put on a calendar day (on the counter screen only, never in
    Google): that date, or every year on that month and day (``year`` None)."""

    __tablename__ = "household_day_stickers"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    year: Mapped[int | None] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    day: Mapped[int] = mapped_column(Integer, nullable=False)
    #: A drawing's name, an emoji, or "mine:<id>" (as on the Pinboard).
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    #: "month": on ``day`` of every month from ``year``/``month`` (the last day
    #: in shorter months). Otherwise ``year`` None is every year.
    repeat: Mapped[str | None] = mapped_column(String(8))
    #: Dates a repeating sticker was taken off just for that day.
    skips: Mapped[list[date]] = mapped_column(
        # A list in SQLite test databases.
        JSON().with_variant(ARRAY(Date), "postgresql"),
        nullable=False,
        server_default="{}",
    )
    #: How it sits on a day: {"2027-01-01": {"turn": 12, "size": 0.8}}, the
    #: turn in degrees and the size a share of the Day view's header strip.
    looks: Mapped[dict[str, dict[str, float]]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdHouseItemRecord(Base):
    """What the household changed about one house job from Oma's list (a
    null keeps the list's own value)."""

    __tablename__ = "household_house_items"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    on: Mapped[bool | None] = mapped_column(Boolean)
    every_months: Mapped[int | None] = mapped_column(Integer)
    last_done: Mapped[date | None] = mapped_column(Date)
    done_by: Mapped[str] = mapped_column(String(80), nullable=False, default="", server_default="")
    #: A one-time fix: True done, False not yet, None not asked.
    fixed: Mapped[bool | None] = mapped_column(Boolean)
    #: last_done before a tick on the screen, so a second tick puts it back.
    prev_done: Mapped[date | None] = mapped_column(Date)
    snoozed_until: Mapped[date | None] = mapped_column(Date)
    asked_on: Mapped[date | None] = mapped_column(Date)
    picked_on: Mapped[date | None] = mapped_column(Date)
    not_sure: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdHouseProsRecord(Base):
    """The last read-only web lookup of local licensed pros for one trade (kept
    90 days). Oma never contacts any of them."""

    __tablename__ = "household_house_pros"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    trade: Mapped[str] = mapped_column(String(40), primary_key=True)
    near: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    #: [{"name", "website", "phone", "license", "why"}]
    pros: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False
    )
    found_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdJoinRecord(Base):
    """A member joining Oma from their own phone: a one-time code a texter
    asked for, then the phone that texted it back. Only the code's hash is
    kept; the phone texts Oma from then on, and gets texts only after YES."""

    __tablename__ = "household_joins"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    member_id: Mapped[UUID] = mapped_column(
        ForeignKey("scheduling_resources.id", ondelete="CASCADE"), nullable=False
    )
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    #: Who asked for the code; told when the member joins.
    by_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(20))
    joined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    welcomed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    said_yes_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdConnectorClientRecord(Base):
    """An assistant app (Claude, ...) that registered itself to ask for Oma's
    read-only connector. Registering opens nothing; a connect code does."""

    __tablename__ = "household_connector_clients"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    redirect_uris: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HouseholdConnectorLinkRecord(Base):
    """One assistant's own sign-in to a household's read-only connector: a
    one-time connect code, then a sign-in code, then its key. Only hashes are
    kept; revoking it stops that assistant alone."""

    __tablename__ = "household_connector_links"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    client_id: Mapped[str | None] = mapped_column(String(64))
    redirect_uri: Mapped[str | None] = mapped_column(String(512))
    challenge: Mapped[str | None] = mapped_column(String(128))
    grant_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    granted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HouseholdConnectorSettingsRecord(Base):
    """What the household lets its connected assistants read (all off)."""

    __tablename__ = "household_connector_settings"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    chores: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    shopping: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class HouseholdConnectorReadRecord(Base):
    """Every read an assistant made (or was refused), for the household."""

    __tablename__ = "household_connector_reads"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    link_id: Mapped[UUID] = mapped_column(
        ForeignKey("household_connector_links.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tool: Mapped[str] = mapped_column(String(40), nullable=False)
    #: "ok", "off" (not on the checklist) or "limited" (too many reads).
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    lines: Mapped[int] = mapped_column(Integer, nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
