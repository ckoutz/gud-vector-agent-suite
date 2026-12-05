"""Oma deletes texted-in cancellations, only after a YES that names each event."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest

from gvas.composition.household_tools import CancelEvents
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.scheduling.household.calendar import DisplayEvent, HouseholdView, Member
from gvas.scheduling.household.display_events import DisplayEventError

LA = ZoneInfo("America/Los_Angeles")
FAMILY, CAM, EMILY = uuid4(), uuid4(), uuid4()
NOW = datetime(2026, 12, 5, 18, tzinfo=UTC)  # 10 AM Saturday in LA


def _member(id_: UUID, name: str, group: bool = False) -> Member:
    return Member(id_, name, None, group, 0, 0, False)


def _event(member: UUID, title: str, hour: int, ref: str) -> DisplayEvent:
    return DisplayEvent(
        id=uuid4(), member_id=member, title=title, all_day=False,
        start=datetime(2026, 12, 5, hour, 30, tzinfo=LA),
        end=datetime(2026, 12, 5, hour + 1, 30, tzinfo=LA), block=None, external_id=ref,
    )  # fmt: skip


class FakeCalendar:
    def __init__(self, events: list[DisplayEvent]) -> None:
        self.events = events
        self.asked: list[tuple[date, date]] = []

    async def time_zone(self, _: UUID) -> str:
        return "America/Los_Angeles"

    async def view(self, _: UUID, start: date, end: date) -> HouseholdView:
        self.asked.append((start, end))
        return HouseholdView(
            "America/Los_Angeles",
            [_member(FAMILY, "Family", True), _member(CAM, "Cam"), _member(EMILY, "Emily")],
            list(self.events), [], None, False, False,
        )  # fmt: skip


class FakeRemover:
    def __init__(self, fail: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        self.removed: list[tuple[UUID, str, str]] = []
        self.fail = fail

    async def remove(self, _: UUID, *, member_id: UUID, ref: str, by: str) -> str:
        if ref in self.fail:
            raise DisplayEventError("That event isn't on the screen any more.")
        self.removed.append((member_id, ref, by))
        return ref


def _tool(events: list[DisplayEvent], remover: FakeRemover | None = None) -> CancelEvents:
    return CancelEvents(
        FakeCalendar(events), remover or FakeRemover(),  # type: ignore[arg-type]
        frozenset({"cam"}), now=lambda: NOW,
    )  # fmt: skip


BUSINESS: Any = SimpleNamespace(business_id=uuid4())
DINNERS = [_event(CAM, "Dinner", 21, "cam-dinner"), _event(FAMILY, "Dinner", 21, "fam-dinner")]


@pytest.mark.asyncio
async def test_one_match_is_named_and_deleted_only_on_apply() -> None:
    remover = FakeRemover()
    tool = _tool([_event(CAM, "Dentist", 15, "dentist"), *DINNERS[1:]], remover)
    plan = await tool.prepare(BUSINESS, {"title": "dentist"})
    assert plan.summary == 'Delete "Dentist" (Cam\'s, Sat Dec 5, 3:30 PM to 4:30 PM) from Google?'
    assert remover.removed == []
    reply = await tool.apply(BUSINESS, plan.arguments)
    assert remover.removed == [(CAM, "dentist", "Oma (text)")]
    assert reply.startswith('Deleted 1: "Dentist"') and "Trash for about 30 days" in reply
    assert await tool.follow_up(BUSINESS, plan.arguments) is None


@pytest.mark.asyncio
async def test_several_matches_ask_which_then_both_works() -> None:
    remover = FakeRemover()
    tool = _tool(DINNERS, remover)
    with pytest.raises(
        OwnerChangeRefusedError, match=r"I found 2: 1\) .*Cam's.*2\) .*Family.*both / all"
    ):
        await tool.prepare(BUSINESS, {"title": "Dinner"})
    one = await tool.prepare(BUSINESS, {"title": "Dinner", "pick": [2]})
    assert "Family" in one.summary and "Cam's" not in one.summary
    both = await tool.prepare(BUSINESS, {"title": "Dinner", "all": True})
    assert both.summary.startswith("Delete these 2 from Google: 1)")
    await tool.apply(BUSINESS, both.arguments)
    assert [ref for _, ref, _ in remover.removed] == ["cam-dinner", "fam-dinner"]
    with pytest.raises(OwnerChangeRefusedError, match="from 1 to 2"):
        await tool.prepare(BUSINESS, {"title": "Dinner", "pick": [3]})


@pytest.mark.asyncio
async def test_emilys_calendar_is_never_touched() -> None:
    remover = FakeRemover()
    tool = _tool([*DINNERS, _event(EMILY, "Dinner", 19, "emily-dinner")], remover)
    plan = await tool.prepare(BUSINESS, {"title": None})
    assert "emily-dinner" not in str(plan.arguments)
    assert plan.summary.endswith("I can't change Emily's calendar.")
    with pytest.raises(OwnerChangeRefusedError, match="can't change Emily's"):
        await _tool([_event(EMILY, "Yoga", 9, "yoga")]).prepare(BUSINESS, {"title": "yoga"})


@pytest.mark.asyncio
async def test_everything_today_lists_all_and_over_five_needs_a_second_yes() -> None:
    remover = FakeRemover()
    many = [_event(FAMILY if n % 2 else CAM, f"Thing {n}", 8 + n, f"ref-{n}") for n in range(7)]
    tool = _tool(many, remover)
    small = await _tool(many[:3]).prepare(BUSINESS, {"title": None})
    assert small.arguments["final"] is True and small.summary.count(') "Thing') == 3

    plan = await tool.prepare(BUSINESS, {"title": None, "day": None})
    assert plan.summary.count(') "Thing') == 7 and "ask once more" in plan.summary
    assert (
        await tool.apply(BUSINESS, plan.arguments) == "OK. One more check before I delete 7 events."
    )
    assert remover.removed == []
    offered = await tool.follow_up(BUSINESS, plan.arguments)
    assert offered is not None and offered[0] == "change_cancel_events"
    second = await tool.prepare(BUSINESS, offered[1])
    assert second.summary.startswith("Second check: really delete all 7")
    reply = await tool.apply(BUSINESS, second.arguments)
    assert len(remover.removed) == 7 and reply.startswith("Deleted 7:")


@pytest.mark.asyncio
async def test_nothing_found_and_a_failed_delete_say_so() -> None:
    with pytest.raises(OwnerChangeRefusedError, match='I don\'t see "Piano"'):
        await _tool(DINNERS).prepare(BUSINESS, {"title": "Piano"})
    remover = FakeRemover(fail={"fam-dinner"})
    tool = _tool(DINNERS, remover)
    plan = await tool.prepare(BUSINESS, {"title": "dinner", "all": True})
    reply = await tool.apply(BUSINESS, plan.arguments)
    assert reply.startswith("Deleted 1:") and "Couldn't delete" in reply
    with pytest.raises(OwnerChangeRefusedError, match="isn't set up"):
        await CancelEvents(FakeCalendar([]), None, frozenset()).prepare(BUSINESS, {})  # type: ignore[arg-type]
