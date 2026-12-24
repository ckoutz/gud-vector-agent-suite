"""Oma moves an event to another calendar in one step ("it's for Cam"), and a
texter's own appointment goes on their calendar."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest

from gvas.composition.household_tools import AddEvent, MoveEvent
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.scheduling.household.calendar import DisplayEvent, HouseholdView, Member
from gvas.scheduling.household.reminders import ReminderError

LA = ZoneInfo("America/Los_Angeles")
FAMILY, CAM, EMILY = uuid4(), uuid4(), uuid4()
NOW = datetime(2026, 12, 16, 19, 30, tzinfo=UTC)  # 11:30 AM Wednesday in LA
BUSINESS: Any = SimpleNamespace(business_id=uuid4(), timezone="America/Los_Angeles")


def _event(member: UUID, title: str, hour: int, ref: str, day: int = 17) -> DisplayEvent:
    return DisplayEvent(
        id=uuid4(), member_id=member, title=title, all_day=False,
        start=datetime(2026, 12, day, hour, 30, tzinfo=LA),
        end=datetime(2026, 12, day, hour + 1, 30, tzinfo=LA), block=None,
        location="Bright Smile Dental", notes="Bring the card", external_id=ref,
    )  # fmt: skip


class FakeCalendar:
    def __init__(self, events: list[DisplayEvent]) -> None:
        self.events = events

    async def time_zone(self, _: UUID) -> str:
        return "America/Los_Angeles"

    async def view(self, _: UUID, start: date, end: date) -> HouseholdView:
        members = [Member(FAMILY, "Family", None, True, 0, 0, False),
                   Member(CAM, "Cam", None, False, 0, 0, False),
                   Member(EMILY, "Emily", None, False, 0, 0, False)]  # fmt: skip
        shown = [
            e
            for e in self.events
            if start <= (e.start.date() if isinstance(e.start, datetime) else e.start) < end
        ]
        return HouseholdView("America/Los_Angeles", members, shown, [], None, False, False)


class FakeEvents:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []
        self.deleted: list[dict[str, Any]] = []

    async def add(self, business_id: UUID, **event: Any) -> None:
        self.added.append(event)

    async def delete(self, business_id: UUID, **event: Any) -> None:
        self.deleted.append(event)


class FakeRemover:
    def __init__(self) -> None:
        self.removed: list[tuple[UUID, str]] = []

    async def remove(self, _: UUID, *, member_id: UUID, ref: str, by: str) -> str:
        self.removed.append((member_id, ref))
        return ref


async def calendar_of(_: UUID, name: str | None) -> tuple[UUID | None, str]:
    said = (name or "").casefold()
    if said == "cam":
        return CAM, "Cam's calendar"
    if said == "emily":
        return None, "the Family calendar (Emily's isn't connected yet)"
    if said in ("", "family"):
        return None, "the Family calendar"
    raise ReminderError(f"I don't know who {name} is.")


def _tool(
    events: list[DisplayEvent], *, asks: bool | None = None
) -> tuple[MoveEvent, FakeEvents, FakeRemover]:
    writer, remover = FakeEvents(), FakeRemover()

    async def asks_yes(_: UUID) -> bool:
        return bool(asks)

    tool = MoveEvent(
        FakeCalendar(events), writer, remover, calendar_of,  # type: ignore[arg-type]
        frozenset({"cam"}), asks_yes=None if asks is None else asks_yes, now=lambda: NOW,
    )  # fmt: skip
    return tool, writer, remover


@pytest.mark.asyncio
async def test_its_for_cam_moves_the_family_event_in_one_step_and_undo_moves_it_back() -> None:
    tool, writer, remover = _tool([_event(FAMILY, "Dentist", 14, "fam-dentist")], asks=False)
    plan = await tool.prepare(BUSINESS, {"title": "Dentist", "day": "2026-12-17", "to": "cam"})
    assert plan.summary == (
        'Move "Dentist" (Family, Thu Dec 17, 2:30 PM to 3:30 PM) to Cam\'s calendar?'
    )
    assert writer.added == [] and remover.removed == []
    assert await tool.instant(BUSINESS) is True

    said, made = await tool.apply_now(BUSINESS, plan.arguments)
    assert said == 'Moved "Dentist" to Cam\'s calendar, Thu Dec 17, 2:30 PM to 3:30 PM.'
    [added] = writer.added
    assert added["member_id"] == CAM and added["title"] == "Dentist"
    assert added["start"] == datetime(2026, 12, 17, 14, 30, tzinfo=LA)
    assert added["end"] == datetime(2026, 12, 17, 15, 30, tzinfo=LA)
    assert added["location"] == "Bright Smile Dental"
    assert added["description"] == "Bring the card"
    assert remover.removed == [(FAMILY, "fam-dentist")]

    assert await tool.undo(BUSINESS, made) == 'Moved "Dentist" back.'
    assert writer.added[1]["member_id"] is None and writer.added[1]["title"] == "Dentist"
    assert writer.deleted == [{"event_id": added["event_id"], "member_id": CAM}]


@pytest.mark.asyncio
async def test_not_the_family_moves_an_all_day_event_to_the_texters_own_calendar() -> None:
    # "I'm working on Christmas" went on Family; "No I'm working not the family".
    working = DisplayEvent(
        id=uuid4(), member_id=FAMILY, title="Working", all_day=True, start=date(2026, 12, 25),
        end=date(2026, 12, 26), block=None, external_id="fam-working",
    )  # fmt: skip
    writer, remover = FakeEvents(), FakeRemover()

    async def texter(_: UUID) -> str | None:
        return "Cam"

    async def asks_yes(_: UUID) -> bool:
        return False

    tool = MoveEvent(
        FakeCalendar([working]), writer, remover, calendar_of,  # type: ignore[arg-type]
        frozenset({"cam"}), asks_yes=asks_yes, texter=texter, now=lambda: NOW,
    )  # fmt: skip
    plan = await tool.prepare(BUSINESS, {"title": "Working", "day": "2026-12-25", "to": "me"})
    assert plan.summary == 'Move "Working" (Family, Fri Dec 25, all day) to Cam\'s calendar?'
    assert await tool.instant(BUSINESS) is True
    said, made = await tool.apply_now(BUSINESS, plan.arguments)
    assert said == 'Moved "Working" to Cam\'s calendar, Fri Dec 25, all day.'
    [added] = writer.added
    assert added["member_id"] == CAM
    assert (added["start"], added["end"]) == (date(2026, 12, 25), date(2026, 12, 26))
    assert remover.removed == [(FAMILY, "fam-working")] and writer.deleted == []
    assert await tool.undo(BUSINESS, made) == 'Moved "Working" back.'


@pytest.mark.asyncio
async def test_a_move_asks_yes_when_the_household_wants_it() -> None:
    assert await _tool([], asks=True)[0].instant(BUSINESS) is False
    assert await _tool([])[0].instant(BUSINESS) is False
    tool, writer, remover = _tool([_event(CAM, "Dentist", 14, "cam-dentist")], asks=True)
    plan = await tool.prepare(BUSINESS, {"title": "dentist", "day": "2026-12-17", "to": "family"})
    assert plan.summary.endswith("to the Family calendar?")
    assert await tool.apply(BUSINESS, plan.arguments) == (
        'Moved "Dentist" to the Family calendar, Thu Dec 17, 2:30 PM to 3:30 PM.'
    )
    assert writer.added[0]["member_id"] is None and remover.removed == [(CAM, "cam-dentist")]


@pytest.mark.asyncio
async def test_moves_refuse_emily_repeats_already_there_and_ask_which() -> None:
    dentist = _event(FAMILY, "Dentist", 14, "fam-dentist")
    tool = _tool([dentist])[0]
    with pytest.raises(OwnerChangeRefusedError, match="Emily's isn't connected yet"):
        await tool.prepare(BUSINESS, {"title": "Dentist", "day": "2026-12-17", "to": "Emily"})
    with pytest.raises(OwnerChangeRefusedError, match="already on the Family calendar"):
        await tool.prepare(BUSINESS, {"title": "Dentist", "day": "2026-12-17", "to": "family"})
    with pytest.raises(OwnerChangeRefusedError, match="repeats"):
        await _tool([_event(FAMILY, "Piano", 9, "abc_20261217")])[0].prepare(
            BUSINESS, {"title": "Piano", "day": "2026-12-17", "to": "cam"}
        )
    with pytest.raises(OwnerChangeRefusedError, match="can't change Emily's"):
        await _tool([_event(EMILY, "Yoga", 9, "yoga")])[0].prepare(
            BUSINESS, {"title": "Yoga", "day": "2026-12-17", "to": "family"}
        )
    on_cam = _tool([_event(CAM, "Dentist", 14, "cam-dentist"),
                    _event(FAMILY, "Dentist cleaning", 16, "fam-cleaning")])[0]  # fmt: skip
    with pytest.raises(OwnerChangeRefusedError, match="already on Cam's calendar"):
        await on_cam.prepare(BUSINESS, {"title": "Dentist", "day": "2026-12-17", "to": "cam"})
    two = _tool([dentist, _event(FAMILY, "Dentist", 16, "fam-dentist-2")])[0]
    with pytest.raises(OwnerChangeRefusedError, match=r"I found 2: 1\) .*2:30 PM.*2\) .*4:30 PM"):
        await two.prepare(BUSINESS, {"title": "Dentist", "day": "2026-12-17", "to": "cam"})
    plan = await two.prepare(
        BUSINESS, {"title": "Dentist", "day": "2026-12-17", "to": "cam", "pick": 2}
    )
    assert plan.arguments["ref"] == "fam-dentist-2"


@pytest.mark.asyncio
async def test_the_texters_own_appointment_goes_on_their_calendar() -> None:
    async def pacific(_: UUID) -> ZoneInfo:
        return LA

    async def texter(_: UUID) -> str | None:
        return "Cam"

    tool = AddEvent(FakeEvents(), pacific, calendar_of, texter=texter)
    dentist = {"title": "Dentist", "start": "2026-12-17T14:30", "end": None}
    mine = await tool.prepare(BUSINESS, {**dentist, "mine": True})
    assert mine.summary.startswith('Add "Dentist" to Cam\'s calendar, Thu Dec 17, 2:30 PM')
    assert mine.arguments["member"] == str(CAM)
    assert (await tool.prepare(BUSINESS, dentist)).summary.startswith(
        'Add "Dentist" to the Family calendar'
    )
    named = await tool.prepare(BUSINESS, {**dentist, "mine": True, "about": "family"})
    assert "the Family calendar" in named.summary

    async def nobody(_: UUID) -> str | None:
        return None

    unknown = AddEvent(FakeEvents(), pacific, calendar_of, texter=nobody)
    assert (
        "the Family calendar"
        in (await unknown.prepare(BUSINESS, {**dentist, "mine": True})).summary
    )
