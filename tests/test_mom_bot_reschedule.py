"""Oma moves an event to a new day or time on the same calendar in one step
("move it to Thursday", "make it 7"), with undo; made-up calendar only."""

from dataclasses import replace
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest

from gvas.composition.household_tools import SENDER, RescheduleEvent
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.scheduling.household.calendar import DisplayEvent, HouseholdView, Member
from gvas.scheduling.household.display_events import KEPT_OFF_SCREEN, DisplayEventError

LA = ZoneInfo("America/Los_Angeles")
FAMILY, CAM, EMILY, ALEX = uuid4(), uuid4(), uuid4(), uuid4()
NOW = datetime(2026, 12, 16, 19, 30, tzinfo=UTC)  # 11:30 AM Wednesday in LA
BUSINESS: Any = SimpleNamespace(business_id=uuid4(), timezone="America/Los_Angeles")


def _timed(member: UUID, title: str, day: int, hour: int, ref: str) -> DisplayEvent:
    return DisplayEvent(
        id=uuid4(), member_id=member, title=title, all_day=False,
        start=datetime(2026, 12, day, hour, 30, tzinfo=LA),
        end=datetime(2026, 12, day, hour + 1, 30, tzinfo=LA), block=None, external_id=ref,
    )  # fmt: skip


def _day(event: DisplayEvent) -> date:
    return event.start.date() if isinstance(event.start, datetime) else event.start


class FakeCalendar:
    def __init__(self, events: list[DisplayEvent]) -> None:
        self.events = events

    async def time_zone(self, _: UUID) -> str:
        return "America/Los_Angeles"

    async def view(self, _: UUID, start: date, end: date) -> HouseholdView:
        members = [Member(FAMILY, "Family", None, True, 0, 0, False),
                   Member(CAM, "Cam", None, False, 0, 0, False),
                   Member(ALEX, "Alex", None, False, 0, 0, False),
                   Member(EMILY, "Emily", None, False, 0, 0, False)]  # fmt: skip
        shown = [e for e in self.events if start <= _day(e) < end]
        return HouseholdView("America/Los_Angeles", members, shown, [], None, False, False)

    async def find(self, business: UUID, words: Any, start: date, end: date) -> HouseholdView:
        return await self.view(business, start, end)


class FakeDisplay:
    def __init__(self, guests: frozenset[str] = frozenset(), fail: bool = False) -> None:
        self.moves: list[tuple[UUID, str, Any, Any]] = []
        self.guests, self.fail = guests, fail

    async def reschedule(self, _: UUID, *, member_id: UUID, ref: str, start: Any, end: Any,
                         by: str) -> None:  # fmt: skip
        if self.fail:
            raise DisplayEventError("Google didn't answer; try again in a minute.")
        self.moves.append((member_id, ref, start, end))

    async def others(self, _: UUID, *, member_id: UUID, ref: str) -> bool:
        return ref in self.guests


def _tool(events: list[DisplayEvent], display: FakeDisplay, texter: str = "Cam") -> Any:
    async def who(_: UUID) -> str:
        return texter

    async def asks_yes(_: UUID) -> bool:
        return False

    return RescheduleEvent(
        FakeCalendar(events), display, frozenset({"cam", "alex"}),  # type: ignore[arg-type]
        asks_yes=asks_yes, texter=who, now=lambda: NOW,
    )  # fmt: skip


@pytest.mark.asyncio
async def test_move_it_to_thursday_changes_the_same_event_once_and_undo_puts_it_back() -> None:
    display = FakeDisplay()
    tool = _tool([_timed(CAM, "Dentist", 17, 15, "den1")], display)
    plan = await tool.prepare(BUSINESS, {"title": "dentist", "day": "2026-12-17",
                                         "to_day": "2026-12-18", "to_time": None})  # fmt: skip
    assert plan.summary == (
        'Move "Dentist" on Cam\'s calendar from Thu Dec 17, 3:30 PM to 4:30 PM '
        "to Fri Dec 18, 3:30 PM to 4:30 PM?"
    )
    assert await tool.instant(BUSINESS) and not tool.asks_first(plan)
    said, made = await tool.apply_now(BUSINESS, plan.arguments)
    assert said == (
        'Moved "Dentist" on Cam\'s calendar from Thu Dec 17, 3:30 PM to 4:30 PM '
        "to Fri Dec 18, 3:30 PM to 4:30 PM."
    )
    assert display.moves == [(CAM, "den1", datetime(2026, 12, 18, 15, 30, tzinfo=LA),
                              datetime(2026, 12, 18, 16, 30, tzinfo=LA))]  # fmt: skip
    assert await tool.undo(BUSINESS, made) == (
        'Moved "Dentist" back to Thu Dec 17, 3:30 PM to 4:30 PM.'
    )
    assert display.moves[-1][2:] == (datetime(2026, 12, 17, 15, 30, tzinfo=LA),
                                     datetime(2026, 12, 17, 16, 30, tzinfo=LA))  # fmt: skip


@pytest.mark.asyncio
async def test_make_it_7_with_no_day_finds_the_next_one_ahead_and_keeps_its_length() -> None:
    display = FakeDisplay()
    events = [_timed(FAMILY, "Dinner with the Parks", 15, 18, "old"),
              _timed(FAMILY, "Dinner with the Parks", 20, 18, "next"),
              _timed(FAMILY, "Dinner with the Parks", 27, 18, "later")]  # fmt: skip
    tool = _tool(events, display)
    plan = await tool.prepare(BUSINESS, {"title": "dinner with the parks", "day": None,
                                         "to_day": None, "to_time": "19:00"})  # fmt: skip
    assert "on the Family calendar from Sun Dec 20, 6:30 PM to 7:30 PM to " in plan.summary
    assert plan.summary.endswith("Sun Dec 20, 7:00 PM to 8:00 PM?")
    await tool.apply_now(BUSINESS, plan.arguments)
    assert display.moves[0][1] == "next"


@pytest.mark.asyncio
async def test_others_calendar_guests_and_repeats_ask_or_say_so() -> None:
    display = FakeDisplay(guests=frozenset({"party"}))
    events = [_timed(ALEX, "Soccer", 17, 9, "soc1"), _timed(CAM, "Party", 18, 17, "party"),
              _timed(CAM, "Standup", 17, 8, "stand_20261217T163000Z")]  # fmt: skip
    tool = _tool(events, display)
    alex = await tool.prepare(BUSINESS, {"title": "Soccer", "day": "2026-12-17",
                                         "to_day": "2026-12-19", "to_time": None})  # fmt: skip
    assert tool.asks_first(alex)
    party = await tool.prepare(BUSINESS, {"title": "Party", "day": None, "to_day": None,
                                          "to_time": "6 pm"})  # fmt: skip
    assert tool.asks_first(party) and party.summary.endswith("Other people are on it.")
    standup = await tool.prepare(BUSINESS, {"title": "standup", "day": "2026-12-17",
                                            "to_day": None, "to_time": "9:00"})  # fmt: skip
    assert not tool.asks_first(standup)
    assert "only this one moves, the others stay" in standup.summary
    said, _ = await tool.apply_now(BUSINESS, standup.arguments)
    assert said.endswith("Only this one moved; the other repeats stay.")
    assert display.moves == [(CAM, "stand_20261217T163000Z",
                              datetime(2026, 12, 17, 9, 0, tzinfo=LA),
                              datetime(2026, 12, 17, 10, 0, tzinfo=LA))]  # fmt: skip


@pytest.mark.asyncio
async def test_refusals_emily_all_day_time_already_then_and_google_failure() -> None:
    allday = DisplayEvent(id=uuid4(), member_id=CAM, title="Working", all_day=True,
                          start=date(2026, 12, 21), end=date(2026, 12, 23), block=None,
                          external_id="work1")  # fmt: skip
    events = [_timed(EMILY, "Yoga", 17, 9, "yoga"), allday, _timed(CAM, "Vet", 17, 10, "vet")]
    display = FakeDisplay()
    tool = _tool(events, display)
    with pytest.raises(OwnerChangeRefusedError, match="can't change Emily's calendar"):
        await tool.prepare(BUSINESS, {"title": "Yoga", "day": "2026-12-17", "to_time": "10:00"})
    with pytest.raises(OwnerChangeRefusedError, match="all day"):
        await tool.prepare(BUSINESS, {"title": "Working", "day": "2026-12-21", "to_time": "9"})
    plan = await tool.prepare(BUSINESS, {"title": "Working", "day": "2026-12-21",
                                         "to_day": "2026-12-28"})  # fmt: skip
    assert "to Mon Dec 28 through Tue Dec 29, all day?" in plan.summary
    with pytest.raises(OwnerChangeRefusedError, match="already then"):
        await tool.prepare(BUSINESS, {"title": "Vet", "day": "2026-12-17", "to_time": "10:30"})
    with pytest.raises(OwnerChangeRefusedError, match="new day or time"):
        await tool.prepare(BUSINESS, {"title": "Vet", "day": "2026-12-17"})
    vet = await tool.prepare(BUSINESS, {"title": "Vet", "day": "2026-12-17", "to_time": "11:00"})
    failing = _tool(events, FakeDisplay(fail=True))
    with pytest.raises(OwnerChangeRefusedError, match="Google didn't take the move"):
        await failing.apply_now(BUSINESS, vet.arguments)
    assert display.moves == []


@pytest.mark.asyncio
async def test_an_event_kept_off_the_screen_is_only_found_by_its_owner() -> None:
    hidden = replace(_timed(ALEX, "Surprise party", 18, 17, "secret"), notes=KEPT_OFF_SCREEN)
    tool = _tool([hidden], FakeDisplay())
    args = {"title": "Surprise party", "day": "2026-12-18", "to_time": "18:00"}
    token = SENDER.set(CAM)
    try:
        with pytest.raises(OwnerChangeRefusedError, match="I don't see"):
            await tool.prepare(BUSINESS, args)
    finally:
        SENDER.reset(token)
    token = SENDER.set(ALEX)
    try:
        assert (await tool.prepare(BUSINESS, args)).arguments["ref"] == "secret"
    finally:
        SENDER.reset(token)


@pytest.mark.asyncio
async def test_a_hidden_exact_match_never_falls_back_to_a_different_event() -> None:
    hidden = replace(_timed(ALEX, "Party", 18, 17, "secret"), notes=KEPT_OFF_SCREEN)
    tool = _tool([hidden, _timed(CAM, "Party planning", 18, 12, "plan")], FakeDisplay())
    with pytest.raises(OwnerChangeRefusedError, match="I don't see"):
        await tool.prepare(BUSINESS, {"title": "Party", "day": "2026-12-18", "to_time": "18:00"})
