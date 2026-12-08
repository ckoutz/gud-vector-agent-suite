from datetime import date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import AddDaySticker, SetYearlySticker
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.day_stickers import DayStickerError, HouseholdDayStickers
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.records import HouseholdStickerRecord
from gvas.scheduling.household.reminders import HouseholdReminders
from gvas.scheduling.household.screen import HouseholdScreen
from scheduling_fixtures import Clock
from test_household_calendar import household
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")
WEEK = {"start": "2027-12-19", "end": "2027-12-26"}


async def _mine(factory: async_sessionmaker[AsyncSession], business_id: UUID, title: str) -> UUID:
    sticker_id = uuid4()
    async with factory() as session, session.begin():
        session.add(
            HouseholdStickerRecord(
                id=sticker_id, business_id=business_id, digest=uuid4().hex, title=title,
                width=100, height=100, created_at=datetime(2026, 12, 7, tzinfo=LA),
            )
        )  # fmt: skip
    return sticker_id


@pytest.mark.asyncio
async def test_a_day_holds_two_stickers_and_every_year_counts_on_each_year(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 8, 9, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    other_id, _ = await _household(factory, clock)
    days = HouseholdDayStickers(factory, clock=clock)
    eve = date(2027, 12, 24)

    tree = await days.add(business_id, eve, "tree", every_year=False)
    await days.add(business_id, eve, "🎄", every_year=False)
    with pytest.raises(DayStickerError) as full:
        await days.add(business_id, eve, "star", every_year=False)
    assert str(full.value) == (
        "Dec 24 already has 2 stickers, the most a day holds. Take one down first."
    )
    # The next year is free, but an every-year one would make three in 2027.
    await days.add(business_id, date(2028, 12, 24), "gift", every_year=False)
    with pytest.raises(DayStickerError):
        await days.add(business_id, date(2026, 12, 24), "star", every_year=True)
    assert await days.remove(business_id, tree)
    assert not await days.remove(business_id, tree)
    yearly = await days.add(business_id, date(2026, 12, 24), "star", every_year=True)
    with pytest.raises(DayStickerError):  # 2028 has its gift and the every-year star
        await days.add(business_id, date(2028, 12, 24), "wreath", every_year=False)
    await days.add(business_id, date(2030, 12, 23), "wreath", every_year=False)

    found = {(s.year, s.month, s.day, s.kind) for s in await days.stickers(business_id)}
    assert found == {
        (2027, 12, 24, "🎄"), (2028, 12, 24, "gift"), (None, 12, 24, "star"),
        (2030, 12, 23, "wreath"),
    }  # fmt: skip
    # Another household sees none of them and can't take one down.
    assert await days.stickers(other_id) == []
    assert not await days.remove(other_id, yearly)

    with pytest.raises(DayStickerError, match="Pick a sticker"):
        await days.add(business_id, eve, "hello", every_year=False)
    theirs = await _mine(factory, other_id, "Paper rose sticker")
    with pytest.raises(DayStickerError, match="isn't in Mine"):
        await days.add(business_id, date(2027, 8, 17), "mine:" + theirs.hex, every_year=False)


@pytest.mark.asyncio
async def test_a_text_names_a_sticker_from_the_drawings_or_mine(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 8, 9, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    days = HouseholdDayStickers(factory, clock=clock)
    rose = await _mine(factory, business_id, "Paper rose sticker")
    await _mine(factory, business_id, "Gold star cut-out")

    assert await days.find(business_id, "tree") == ("tree", "tree")
    assert await days.find(business_id, "the cake sticker") == ("cake", "birthday cake")
    assert await days.find(business_id, "rose") == ("mine:" + rose.hex, "Paper rose")
    assert await days.find(business_id, "🎂") == ("🎂", "🎂")
    # The drawing first, unless they say it's theirs.
    assert await days.find(business_id, "gold star") == ("star", "gold star")
    assert (await days.find(business_id, "my gold star"))[0].startswith("mine:")
    assert await days.find(business_id, "flag") == ("flag", "flag")
    with pytest.raises(DayStickerError, match="Which sticker"):
        await days.find(business_id, "washi tape")
    with pytest.raises(DayStickerError, match='don\'t see a "unicorn" sticker'):
        await days.find(business_id, "unicorn")


@pytest.mark.asyncio
async def test_texting_put_the_tree_on_dec_24_and_undo(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 8, 9, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    reminders = HouseholdReminders(factory)
    days = HouseholdDayStickers(factory, clock=clock)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tool = AddDaySticker(reminders, days)
    assert await tool.instant(business) is True

    plan = await tool.prepare(business, {"sticker": "tree", "month": 12, "day": 24, "year": 2030})
    assert plan.summary == "Put the tree sticker on Dec 24?"
    said, made = await tool.apply_now(business, plan.arguments)
    assert said == "Put the tree sticker on Tue, Dec 24."
    [one] = await days.stickers(business_id)
    assert (one.year, one.month, one.day, one.kind) == (2030, 12, 24, "tree")
    assert await tool.undo(business, made) == "Took that sticker off the day."
    assert await days.stickers(business_id) == []
    assert await tool.undo(business, made) == "That sticker is off the day already."

    # No year said: the next Aug 17; "every year" repeats.
    rose = await _mine(factory, business_id, "Paper rose sticker")
    plan = await tool.prepare(
        business, {"sticker": "rose", "month": 8, "day": 17, "every_year": True}
    )
    assert plan.summary == "Put the Paper rose sticker on Aug 17 every year?"
    said, _ = await tool.apply_now(business, plan.arguments)
    assert said.endswith("Aug 17 and every year after.")
    [kept] = await days.stickers(business_id)
    assert (kept.year, kept.kind) == (None, "mine:" + rose.hex)

    with pytest.raises(OwnerChangeRefusedError, match="has passed"):
        await tool.prepare(business, {"sticker": "tree", "month": 12, "day": 24, "year": 2020})
    with pytest.raises(OwnerChangeRefusedError, match="Say the day"):
        await tool.prepare(business, {"sticker": "tree", "month": 2, "day": 30})
    await days.add(business_id, date(2031, 8, 17), "heart", every_year=False)
    plan = await tool.prepare(business, {"sticker": "star", "month": 8, "day": 17, "year": 2031})
    with pytest.raises(OwnerChangeRefusedError, match="already has 2 stickers"):
        await tool.apply_now(business, plan.arguments)


@pytest.mark.asyncio
async def test_a_birthday_sticker_can_change_and_undo_puts_the_cake_back(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 8, 9, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    reminders = HouseholdReminders(factory)
    days = HouseholdDayStickers(factory, clock=clock)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    emily, surprise = uuid4(), uuid4()
    await reminders.keep_yearly(
        business_id, event_id=emily, title="Emily's birthday", month=8, day=17, since=None,
        private=False,
    )  # fmt: skip
    await reminders.keep_yearly(
        business_id, event_id=surprise, title="Emily's surprise party", month=8, day=20,
        since=None, private=True,
    )  # fmt: skip
    assert [y.sticker for y in await reminders.yearly(business_id)] == [None]

    tool = SetYearlySticker(reminders, days)
    plan = await tool.prepare(business, {"which": "Emily's birthday", "sticker": "balloon"})
    assert plan.summary == "Show the balloon sticker for Emily's birthday?"
    said, made = await tool.apply_now(business, plan.arguments)
    assert said == "Emily's birthday shows the balloon sticker now."
    assert [y.sticker for y in await reminders.yearly(business_id)] == ["balloon"]
    assert await tool.undo(business, made) == "Put Emily's birthday's earlier sticker back."
    assert [y.sticker for y in await reminders.yearly(business_id)] == [None]

    with pytest.raises(OwnerChangeRefusedError, match="don't see that birthday"):
        await tool.prepare(business, {"which": "surprise party", "sticker": "balloon"})
    with pytest.raises(DayStickerError):
        await days.set_yearly(business_id, surprise, "balloon")


@pytest.mark.asyncio
async def test_the_screen_puts_on_shows_and_takes_down_day_stickers(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, _ = await household(factory, clock)
    other_id, _ = await household(factory, clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    kitchen = await links.issue(business_id, "Kitchen")
    theirs = await links.issue(other_id, "Theirs")
    reminders = HouseholdReminders(factory)
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            screen=HouseholdScreen(factory, clock=clock), reminders=reminders,
            day_stickers=HouseholdDayStickers(factory, clock=clock),
        )
    )  # fmt: skip

    def key(issued) -> dict[str, str]:  # type: ignore[no-untyped-def]
        return {"Authorization": f"Bearer {issued.token}"}

    path = "/v1/household/display/day-stickers"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        body = {"day": "2027-12-24", "kind": "tree"}
        assert (await api.post(path, json=body)).status_code == 401
        put = await api.post(path, json=body, headers=key(kitchen))
        assert put.status_code == 201 and put.headers["cache-control"] == "no-store"
        assert put.json() == {
            "id": put.json()["id"], "year": 2027, "month": 12, "day": 24, "kind": "tree",
        }  # fmt: skip
        every = await api.post(
            path, json={"day": "2027-12-24", "kind": "🎄", "every_year": True},
            headers=key(kitchen),
        )  # fmt: skip
        assert every.json()["year"] is None
        third = await api.post(path, json={**body, "kind": "star"}, headers=key(kitchen))
        assert third.status_code == 422
        assert third.json()["detail"].startswith("Dec 24 already has 2 stickers")

        shown = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert {(d["year"], d["kind"]) for d in shown.json()["day_stickers"]} == {
            (2027, "tree"), (None, "🎄"),
        }  # fmt: skip
        theirs_view = await api.get("/v1/household/display", params=WEEK, headers=key(theirs))
        assert theirs_view.json()["day_stickers"] == []

        tree = put.json()["id"]
        assert (await api.delete(f"{path}/{tree}", headers=key(theirs))).status_code == 204
        assert len((await api.get("/v1/household/display", params=WEEK,
                                  headers=key(kitchen))).json()["day_stickers"]) == 2  # fmt: skip
        assert (await api.delete(f"{path}/{tree}", headers=key(kitchen))).status_code == 204
        assert (await api.delete(f"{path}/{tree}", headers=key(kitchen))).status_code == 204
        after = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert [d["kind"] for d in after.json()["day_stickers"]] == ["🎄"]

        # A birthday's own sticker: changed, then back to the cake.
        emily = uuid4()
        await reminders.keep_yearly(
            business_id, event_id=emily, title="Emily's birthday", month=8, day=17,
            since=None, private=False,
        )  # fmt: skip
        sticker = f"/v1/household/display/yearly/{emily}/sticker"
        assert (
            await api.put(sticker, json={"kind": "balloon"}, headers=key(theirs))
        ).status_code == 404
        assert (
            await api.put(sticker, json={"kind": "balloon"}, headers=key(kitchen))
        ).status_code == 204
        assert [y.sticker for y in await reminders.yearly(business_id)] == ["balloon"]
        assert (
            await api.put(sticker, json={"kind": None}, headers=key(kitchen))
        ).status_code == 204
        assert [y.sticker for y in await reminders.yearly(business_id)] == [None]
