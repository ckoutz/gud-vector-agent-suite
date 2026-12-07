from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.dinner import PICK, HouseholdDinner, Idea, Prefs, parse_vote
from gvas.scheduling.household.groceries import HouseholdGroceries
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import Clock
from test_household_reminders import CAM_PHONE, LA, Texter, _household


class Ideas:
    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []

    async def suggest(self, **ask: Any) -> list[Idea]:
        self.asked.append(ask)
        n = len(self.asked)
        return [
            Idea(f"Tacos {n}", 30, ("tortillas", "beef", "salt")),
            Idea(f"Pasta {n}", 25, ("penne",)),
            Idea(f"Curry {n}", 40, ("coconut milk",), new=True),
        ]


class Now:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def test_votes_read_from_texts_with_typos() -> None:
    assert [parse_vote(t) for t in ("2", " #3 ", "option 1", "none", "Nope", "neither")] == [
        2, 3, 1, 0, 0, 0,
    ]  # fmt: skip
    assert parse_vote("ugh just pick for us") == PICK
    assert parse_vote("you choose lol") == PICK
    assert parse_vote("just pick") == PICK
    assert parse_vote("2)") == 2
    for other in ("2 kids at practice tonight", "Can you pick up milk?", "No, move it to 7 PM"):
        assert parse_vote(other) is None


async def _setup(
    factory: async_sessionmaker[AsyncSession], now: Now
) -> tuple[Any, dict[str, Any], HouseholdDinner, Ideas, Texter]:
    business_id, ids = await _household(factory, Clock(now.at))
    await HouseholdReminders(factory).consent(
        business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron"
    )
    ideas, texter = Ideas(), Texter()
    dinner = HouseholdDinner(factory, ideas, clock=now)
    for name in ("Cam", "Emily"):
        await dinner.set_prefs(business_id, Prefs(ids[name], name, favourites="Tacos"))
    await dinner.set_setup(business_id, {now.at.weekday(): ids["Emily"]}, ["salt"])
    return business_id, ids, dinner, ideas, texter


@pytest.mark.asyncio
async def test_a_match_wins_and_its_ingredients_go_on_the_list(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    now = Now(datetime(2026, 12, 8, 15, 31, tzinfo=LA))
    business_id, ids, dinner, ideas, texter = await _setup(factory, now)
    await dinner.send_due(texter)
    assert ideas.asked[0]["cook"] == "Emily"
    [(_, phone, text, _)] = texter.sent
    assert phone == CAM_PHONE and text.startswith("Dinner ideas:\n1. Tacos 1 (30 min)")
    assert await dinner.vote(business_id, ids["Cam"], 1, by_text=True) == "Got Cam's vote: Tacos 1"
    said = await dinner.vote(business_id, ids["Emily"], 1)
    assert said == (
        "Tonight: Tacos 1. Everyone picked. Added tortillas, beef to the shopping list."
    )
    tonight = await dinner.tonight(business_id)
    assert tonight is not None and tonight.tonight is not None
    assert tonight.tonight.title == "Tacos 1"
    assert [g.text for g in await HouseholdGroceries(factory).items(business_id)] == [
        "tortillas", "beef",
    ]  # fmt: skip
    await dinner.send_due(texter)
    assert texter.sent[-1][2] == said
    await dinner.send_due(texter)
    assert len(texter.sent) == 2


@pytest.mark.asyncio
async def test_no_match_gets_one_fresh_round_then_oma_offers_to_choose(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    now = Now(datetime(2026, 12, 8, 15, 31, tzinfo=LA))
    business_id, ids, dinner, ideas, texter = await _setup(factory, now)
    await dinner.send_due(texter)
    await dinner.vote(business_id, ids["Cam"], 1)
    said = await dinner.vote(business_id, ids["Emily"], 2)
    assert said.startswith("No match, so here are three more:\n1. Tacos 2")
    assert "Tacos 1" in ideas.asked[1]["turned_down"]
    await dinner.vote(business_id, ids["Cam"], 0)
    assert await dinner.vote(business_id, ids["Emily"], 3) == "Still no match. Want me to choose?"
    said = await dinner.vote(business_id, ids["Cam"], PICK)
    assert said.startswith("Tonight: Curry 2. Oma picked.")


@pytest.mark.asyncio
async def test_after_45_minutes_a_lone_vote_wins_and_says_so(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    now = Now(datetime(2026, 12, 8, 15, 31, tzinfo=LA))
    business_id, ids, dinner, _ideas, texter = await _setup(factory, now)
    await dinner.send_due(texter)
    await dinner.vote(business_id, ids["Emily"], 2)
    now.at += timedelta(minutes=44)
    await dinner.send_due(texter)
    plan = await dinner.tonight(business_id)
    assert plan is not None and plan.winner is None
    now.at += timedelta(minutes=2)
    await dinner.send_due(texter)
    plan = await dinner.tonight(business_id)
    assert plan is not None and plan.said.startswith(
        "Tonight: Pasta 1. Cam didn't vote, so Emily's pick wins."
    )


@pytest.mark.asyncio
async def test_when_cam_is_flying_the_round_is_on_the_screen_only(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    now = Now(datetime(2026, 12, 8, 15, 31, tzinfo=LA))
    business_id, ids, _dinner, _ideas, texter = await _setup(factory, now)

    async def flying(_business: Any, _day: date) -> bool:
        return True

    dinner = HouseholdDinner(factory, Ideas(), flying=flying, clock=now)
    await dinner.send_due(texter)
    assert texter.sent == []
    assert await dinner.tonight(business_id) is not None


@pytest.mark.asyncio
async def test_a_vote_texted_in_is_answered_once_not_texted_again(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    now = Now(datetime(2026, 12, 8, 15, 31, tzinfo=LA))
    business_id, ids, dinner, _ideas, texter = await _setup(factory, now)
    await dinner.send_due(texter)
    await dinner.vote(business_id, ids["Emily"], 2)
    said = await dinner.vote(business_id, ids["Cam"], 2, by_text=True)
    assert said.startswith("Tonight: Pasta 1.")
    await dinner.send_due(texter)
    assert len(texter.sent) == 1


@pytest.mark.asyncio
async def test_no_fresh_ideas_falls_back_to_oma_choosing(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    now = Now(datetime(2026, 12, 8, 15, 31, tzinfo=LA))
    business_id, ids, dinner, ideas, texter = await _setup(factory, now)
    await dinner.send_due(texter)

    async def broken(**_: Any) -> list[Idea]:
        raise RuntimeError("model down")

    ideas.suggest = broken  # type: ignore[method-assign]
    await dinner.vote(business_id, ids["Cam"], 1)
    assert await dinner.vote(business_id, ids["Emily"], 2) == "Still no match. Want me to choose?"
