from datetime import date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import AddDaySticker, RemoveDaySticker, SetYearlySticker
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
async def test_a_day_holds_one_sticker_and_every_year_counts_on_each_year(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 8, 9, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    other_id, _ = await _household(factory, clock)
    days = HouseholdDayStickers(factory, clock=clock)
    eve = date(2027, 12, 24)

    tree = await days.add(business_id, eve, "tree", every_year=False)
    with pytest.raises(DayStickerError) as full:
        await days.add(business_id, eve, "🎄", every_year=False)
    assert str(full.value) == (
        "Dec 24 already has the tree sticker. Take it down first, or say replace it with 🎄."
    )
    # The next year is free, but an every-year one would make two in 2027 and 2028.
    gift = await days.add(business_id, date(2028, 12, 24), "gift", every_year=False)
    with pytest.raises(DayStickerError):
        await days.add(business_id, date(2026, 12, 24), "star", every_year=True)
    assert await days.remove(business_id, tree)
    assert not await days.remove(business_id, tree)
    assert await days.remove(business_id, gift)
    yearly = await days.add(business_id, date(2026, 12, 24), "star", every_year=True)
    with pytest.raises(DayStickerError, match="Dec 24 already has the gold star sticker"):
        await days.add(business_id, date(2028, 12, 24), "wreath", every_year=False)
    wreath = await days.add(business_id, date(2030, 12, 23), "wreath", every_year=False)
    # A move alone sent for every day on a one-date sticker: that day, usual turn and size.
    assert await days.set_look(business_id, wreath, date(2030, 12, 23), nx=0.1, every=True)
    (one,) = [s for s in await days.stickers(business_id) if s.kind == "wreath"]
    assert [(k.turn, k.size, k.nx) for k in one.looks] == [(0, 0.9, 0.1)]

    found = {(s.year, s.month, s.day, s.kind) for s in await days.stickers(business_id)}
    assert found == {(None, 12, 24, "star"), (2030, 12, 23, "wreath")}
    # Another household sees none of them and can't take one down.
    assert await days.stickers(other_id) == []
    assert not await days.remove(other_id, yearly)

    with pytest.raises(DayStickerError, match="Pick a sticker"):
        await days.add(business_id, eve, "hello", every_year=False)
    theirs = await _mine(factory, other_id, "Paper rose sticker")
    with pytest.raises(DayStickerError, match="isn't in Ours"):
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
    assert await days.find(business_id, "the rose sticker from Ours") == (
        "mine:" + rose.hex,
        "Paper rose",
    )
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
    heart = await days.add(business_id, date(2031, 8, 18), "heart", every_year=False)
    asked = {"sticker": "star", "month": 8, "day": 18, "year": 2031}
    plan = await tool.prepare(business, asked)
    with pytest.raises(OwnerChangeRefusedError) as full:
        await tool.apply_now(business, plan.arguments)
    assert str(full.value) == (
        "Aug 18 already has the heart sticker. Take it down first, or say replace it with "
        "gold star."
    )
    # "replace it": the heart comes off, and undo puts it back.
    plan = await tool.prepare(business, {**asked, "replace": True})
    assert plan.summary == "Replace Aug 18's sticker with the gold star sticker?"
    said, made = await tool.apply_now(business, plan.arguments)
    assert said == "Put the gold star sticker on Mon, Aug 18 in place of the one there."
    on_18 = [d for d in await days.stickers(business_id) if d.on(date(2031, 8, 18))]
    assert [d.kind for d in on_18] == ["star"]
    assert await tool.undo(business, made) == (
        "Took that sticker off the day and put the earlier one back."
    )
    on_18 = [d for d in await days.stickers(business_id) if d.on(date(2031, 8, 18))]
    assert [(d.id, d.kind) for d in on_18] == [(heart, "heart")]
    # Undo after the day got another sticker leaves that one alone.
    plan = await tool.prepare(business, {**asked, "replace": True})
    _, made = await tool.apply_now(business, plan.arguments)
    star = next(d.id for d in await days.stickers(business_id) if d.kind == "star")
    assert await days.remove(business_id, star)
    gift = await days.add(business_id, date(2031, 8, 18), "gift")
    assert await tool.undo(business, made) == (
        "Took that sticker off the day. The earlier one stays off: the day has another now."
    )
    on_18 = [d for d in await days.stickers(business_id) if d.on(date(2031, 8, 18))]
    assert [d.id for d in on_18] == [gift]
    # An every-year swap leaves earlier years' stickers be.
    past = await days.add(business_id, date(2026, 12, 20), "tree")
    await days.replace(business_id, date(2027, 12, 20), "star", every_year=True)
    assert past in {d.id for d in await days.stickers(business_id)}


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
            "repeat": None, "skips": [], "looks": {}, "every_look": None,
        }  # fmt: skip
        every = await api.post(
            path, json={"day": "2027-12-25", "kind": "🎄", "every_year": True},
            headers=key(kitchen),
        )  # fmt: skip
        assert (every.json()["year"], every.json()["repeat"]) == (None, "year")
        third = await api.post(path, json={**body, "kind": "star"}, headers=key(kitchen))
        assert third.status_code == 422
        assert third.json()["detail"].startswith("Dec 24 already has the tree sticker.")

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

        # Every month, then off just one day.
        bunny = await api.post(
            path, json={"day": "2027-01-01", "kind": "gift", "every_month": True},
            headers=key(kitchen),
        )  # fmt: skip
        assert (bunny.json()["repeat"], bunny.json()["year"], bunny.json()["month"]) == (
            "month", 2027, 1,
        )  # fmt: skip
        one = await api.delete(
            f"{path}/{bunny.json()['id']}", params={"only": "2027-02-01"}, headers=key(kitchen)
        )
        assert one.status_code == 204
        kept = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert [d["skips"] for d in kept.json()["day_stickers"] if d["kind"] == "gift"] == [
            ["2027-02-01"]
        ]

        # Turned and sized on one day of a repeating one, that day only.
        gift = bunny.json()["id"]
        look = f"{path}/{gift}/look"
        turned = {"day": "2027-03-01", "turn": -25, "size": 0.9}
        assert (await api.put(look, json=turned, headers=key(theirs))).status_code == 404
        assert (await api.put(look, json=turned, headers=key(kitchen))).status_code == 204
        assert (await api.put(look, json={**turned, "turn": 20, "size": 0.6},
                              headers=key(kitchen))).status_code == 204  # fmt: skip
        assert (await api.put(look, json={**turned, "day": "2027-02-01"},
                              headers=key(kitchen))).status_code == 422  # fmt: skip
        assert (await api.put(look, json={**turned, "day": "2027-03-02"},
                              headers=key(kitchen))).status_code == 422  # fmt: skip
        assert (await api.put(look, json={**turned, "size": 1.5},
                              headers=key(kitchen))).status_code == 422  # fmt: skip
        assert (await api.put(look, json={**turned, "turn": 200},
                              headers=key(kitchen))).status_code == 422  # fmt: skip
        assert (await api.put(f"{path}/{tree}/look", json=turned,
                              headers=key(kitchen))).status_code == 404  # fmt: skip
        looked = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert [d["looks"] for d in looked.json()["day_stickers"] if d["kind"] == "gift"] == [
            {"2027-03-01": {"turn": 20, "size": 0.6, "x": None, "y": None, "nx": None, "ny": None}}
        ]
        moved = {**turned, "x": 0.25, "y": 1}
        assert (await api.put(look, json=moved, headers=key(kitchen))).status_code == 204
        assert (await api.put(look, json={**moved, "x": 1.2},
                              headers=key(kitchen))).status_code == 422  # fmt: skip
        placed = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert [d["looks"] for d in placed.json()["day_stickers"] if d["kind"] == "gift"] == [
            {"2027-03-01": {"turn": -25, "size": 0.9, "x": 0.25, "y": 1.0, "nx": None, "ny": None}}
        ]
        assert [d["looks"] for d in looked.json()["day_stickers"] if d["kind"] == "🎄"] == [{}]

        # Every month: all its days take the turn and size, each keeps its spot.
        all_of = {"day": "2027-04-01", "turn": 10, "size": 0.5, "every": True}
        assert (await api.put(look, json=all_of, headers=key(kitchen))).status_code == 204
        all_days = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        gift_out = [d for d in all_days.json()["day_stickers"] if d["kind"] == "gift"][0]
        assert gift_out["every_look"] == {
            "turn": 10,
            "size": 0.5,
            "x": None,
            "y": None,
            "nx": None,
            "ny": None,
        }
        assert gift_out["looks"] == {
            "2027-03-01": {"turn": 10, "size": 0.5, "x": 0.25, "y": 1.0, "nx": None, "ny": None}
        }
        assert (await api.put(look, json={**all_of, "every": False, "turn": 0},
                              headers=key(kitchen))).status_code == 204  # fmt: skip
        one = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        gift_out = [d for d in one.json()["day_stickers"] if d["kind"] == "gift"][0]
        assert gift_out["every_look"] == {
            "turn": 10,
            "size": 0.5,
            "x": None,
            "y": None,
            "nx": None,
            "ny": None,
        }
        assert gift_out["looks"]["2027-04-01"] == {
            "turn": 0,
            "size": 0.5,
            "x": None,
            "y": None,
            "nx": None,
            "ny": None,
        }

        # Nudged in Month and Week on every day: the nudge goes on all its days too.
        nudged = {**all_of, "nx": -0.2, "ny": 0.1}
        assert (await api.put(look, json=nudged, headers=key(kitchen))).status_code == 204
        assert (await api.put(look, json={**nudged, "nx": -0.6},
                              headers=key(kitchen))).status_code == 422  # fmt: skip
        out = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        gift_out = [d for d in out.json()["day_stickers"] if d["kind"] == "gift"][0]
        assert gift_out["every_look"] == {
            "turn": 10,
            "size": 0.5,
            "x": None,
            "y": None,
            "nx": -0.2,
            "ny": 0.1,
        }
        assert gift_out["looks"]["2027-03-01"] == {
            "turn": 10,
            "size": 0.5,
            "x": 0.25,
            "y": 1.0,
            "nx": -0.2,
            "ny": 0.1,
        }
        # Then turned on one day only: it keeps its spot and nudge there.
        one_day = {"day": "2027-03-01", "turn": 30, "size": 0.5}
        assert (await api.put(look, json=one_day, headers=key(kitchen))).status_code == 204
        out = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        gift_out = [d for d in out.json()["day_stickers"] if d["kind"] == "gift"][0]
        assert gift_out["looks"]["2027-03-01"] == {
            "turn": 30, "size": 0.5, "x": 0.25, "y": 1.0, "nx": -0.2, "ny": 0.1,
        }  # fmt: skip
        # A move alone on every day: each keeps its own turn and size.
        spot_only = {"day": "2027-04-01", "nx": 0.05, "ny": -0.1, "every": True}
        assert (await api.put(look, json=spot_only, headers=key(kitchen))).status_code == 204
        assert (await api.put(look, json={**spot_only, "every": False},
                              headers=key(kitchen))).status_code == 422  # fmt: skip
        out = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        gift_out = [d for d in out.json()["day_stickers"] if d["kind"] == "gift"][0]
        assert gift_out["looks"]["2027-03-01"] == {
            "turn": 30, "size": 0.5, "x": 0.25, "y": 1.0, "nx": 0.05, "ny": -0.1,
        }  # fmt: skip
        assert gift_out["every_look"] == {
            "turn": 10, "size": 0.5, "x": None, "y": None, "nx": 0.05, "ny": -0.1,
        }  # fmt: skip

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


@pytest.mark.asyncio
async def test_every_month_uses_the_last_day_in_shorter_months_and_one_day_can_come_off(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 8, 9, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    days = HouseholdDayStickers(factory, clock=clock)

    bunny = await days.add(business_id, date(2027, 1, 1), "🐰", every_month=True)
    end = await days.add(business_id, date(2027, 1, 31), "star", every_month=True)
    (b,) = [d for d in await days.stickers(business_id) if d.id == bunny]
    (e,) = [d for d in await days.stickers(business_id) if d.id == end]
    assert (b.repeat, b.on(date(2027, 6, 1)), b.on(date(2026, 12, 1))) == ("month", True, False)
    assert [e.on(date(2027, 2, 28)), e.on(date(2028, 2, 29)), e.on(date(2027, 4, 30))] == [
        True, True, True,
    ]  # fmt: skip
    assert e.on(date(2027, 3, 30)) is False

    # The 1st holds the bunny: nothing else goes on any 1st.
    with pytest.raises(DayStickerError, match="Mar 1 already has the 🐰 sticker"):
        await days.add(business_id, date(2027, 3, 1), "tree", every_year=False)
    with pytest.raises(DayStickerError, match="Jan 1 already has the 🐰 sticker"):
        await days.add(business_id, date(2027, 1, 1), "gift", every_month=True)
    # "replace it" on Mar 1 takes the bunny off just that day; putting it back undoes it.
    tree, replaced = await days.replace(business_id, date(2027, 3, 1), "tree")
    (b,) = [d for d in await days.stickers(business_id) if d.id == bunny]
    assert (b.on(date(2027, 3, 1)), b.on(date(2027, 4, 1))) == (False, True)
    assert await days.remove(business_id, tree)
    await days.put_back(business_id, replaced)
    (b,) = [d for d in await days.stickers(business_id) if d.id == bunny]
    assert b.on(date(2027, 3, 1))
    assert await days.remove(business_id, end)
    # Starting in February, the 31st is still the 31st.
    feb = await days.add(business_id, date(2027, 2, 28), "heart", every_month=True, month_day=31)
    (f,) = [d for d in await days.stickers(business_id) if d.id == feb]
    assert (f.day, f.on(date(2027, 2, 28)), f.on(date(2027, 3, 31))) == (31, True, True)

    # Just this day, then every month.
    assert await days.skip(business_id, bunny, date(2027, 2, 1))
    (b,) = [d for d in await days.stickers(business_id) if d.id == bunny]
    assert (b.on(date(2027, 2, 1)), b.on(date(2027, 3, 1))) == (False, True)
    assert await days.remove(business_id, bunny)
    assert bunny not in {d.id for d in await days.stickers(business_id)}


@pytest.mark.asyncio
async def test_texting_the_bunny_on_the_first_of_every_month(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 8, 9, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    await _mine(factory, business_id, "Bunny sticker")
    days = HouseholdDayStickers(factory, clock=clock)
    reminders = HouseholdReminders(factory, clock=clock)
    tool = AddDaySticker(reminders, days)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")

    plan = await tool.prepare(business, {"sticker": "bunny", "day": 1, "every_month": True,
                                         "month": 1, "year": 2027})  # fmt: skip
    reply, made = await tool.apply_now(business, plan.arguments)
    assert reply == "Put the Bunny sticker on the 1st of every month, starting Fri, Jan 1."
    (b,) = await days.stickers(business_id)
    assert (b.year, b.month, b.day, b.repeat) == (2027, 1, 1, "month")
    assert await tool.undo(business, made) == "Took that sticker off the day."

    # No start said: the next one that hasn't passed.
    plan = await tool.prepare(
        business, {"sticker": "bunny", "month": None, "day": 1, "every_month": True}
    )
    assert plan.summary.startswith("Put the Bunny sticker on the 1st of every month, from ")
    assert date.fromisoformat(str(plan.arguments["on"])) >= datetime.now(LA).date()
    later = datetime.now(LA).year + 2
    plan = await tool.prepare(
        business, {"sticker": "bunny", "month": None, "year": later, "day": 1, "every_month": True}
    )
    assert plan.arguments["on"] == f"{later}-01-01"
    plan = await tool.prepare(business, {"sticker": "bunny", "day": 31, "every_month": True})
    assert plan.summary.startswith("Put the Bunny sticker on the 31st of every month (the last")
    reply, _ = await tool.apply_now(business, plan.arguments)
    (end,) = await days.stickers(business_id)
    assert (end.day, end.repeat) == (31, "month") and "starting " in reply


@pytest.mark.asyncio
async def test_texting_take_the_cake_off_a_day_names_it_and_undo_puts_it_back(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 29, 9, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    days = HouseholdDayStickers(factory, clock=clock)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tool = RemoveDaySticker(HouseholdReminders(factory), days)
    assert await tool.instant(business) is True
    await days.add(business_id, date(2027, 1, 6), "cake", every_year=False)
    tree = await days.add(business_id, date(2027, 1, 16), "tree", every_year=True)

    plan = await tool.prepare(business, {"month": 1, "day": 6, "sticker": None})
    assert plan.summary == "Take the sticker off Jan 6?"
    said, made = await tool.apply_now(business, plan.arguments)
    assert said == (
        'Took the birthday cake sticker off Wed, Jan 6, 2027. Text "undo" to put it back.'
    )
    assert [s.month for s in await days.stickers(business_id)] == [1]
    assert await tool.undo(business, made) == "Put the sticker back on the day."
    assert sorted((s.month, s.day) for s in await days.stickers(business_id)) == [(1, 6), (1, 16)]

    # A repeating one comes off just that day.
    plan = await tool.prepare(business, {"month": 1, "day": 16, "sticker": "tree"})
    said, made = await tool.apply_now(business, plan.arguments)
    assert said == (
        "Took the tree sticker off Sat, Jan 16, 2027. It stays on its other days. "
        'Text "undo" to put it back.'
    )
    [kept] = [s for s in await days.stickers(business_id) if s.id == tree]
    assert kept.skips == (date(2027, 1, 16),) and kept.on(date(2028, 1, 16))
    await tool.undo(business, made)
    [kept] = [s for s in await days.stickers(business_id) if s.id == tree]
    assert kept.skips == ()

    with pytest.raises(OwnerChangeRefusedError, match="doesn't have a sticker"):
        await tool.prepare(business, {"month": 1, "day": 7})
    with pytest.raises(OwnerChangeRefusedError, match="doesn't have that sticker"):
        await tool.prepare(business, {"month": 1, "day": 6, "sticker": "tree"})
