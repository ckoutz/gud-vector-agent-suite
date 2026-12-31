from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import SENDER, StartTimer, StopTimer
from gvas.composition.pilot import _PilotWords
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.records import HouseholdMemberRecord, HouseholdTimerTextRecord
from gvas.scheduling.household.reminders import JOINED_SOURCE, HouseholdReminders
from gvas.scheduling.household.timers import TEXTS_PER_DAY, HouseholdTimers
from scheduling_fixtures import Clock
from test_household_reminders import CAM_PHONE, Texter, _household

LA = ZoneInfo("America/Los_Angeles")
WEEK = {"start": "2026-12-01", "end": "2026-12-08"}
PATH = "/v1/household/display"


@pytest.mark.asyncio
async def test_screen_timers_count_down_on_every_screen_and_stop_once(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    other_id, _ = await _household(factory, Clock(start))
    now = [start]
    timers = HouseholdTimers(factory, clock=lambda: now[0])
    links = HouseholdDisplayLinks(factory, clock=Clock(start))
    kitchen, hall = (
        await links.issue(business_id, "Kitchen"),
        await links.issue(business_id, "Hall"),
    )
    theirs = await links.issue(other_id, "Theirs")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=Clock(start)),
            HouseholdChores(factory, clock=Clock(start)), timers=timers, clock=lambda: now[0],
        )
    )  # fmt: skip

    def key(issued) -> dict[str, str]:  # type: ignore[no-untyped-def]
        return {"Authorization": f"Bearer {issued.token}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        assert (await api.post(PATH + "/timers", json={"seconds": 60})).status_code == 401
        pasta = await api.post(
            PATH + "/timers", json={"label": "  Pasta  ", "seconds": 540}, headers=key(kitchen)
        )
        assert pasta.status_code == 201 and pasta.headers["cache-control"] == "no-store"
        assert pasta.json()["label"] == "Pasta"
        oven = await api.post(PATH + "/timers", json={"seconds": 60}, headers=key(hall))
        assert oven.json()["label"] == "Timer"
        for bad in ({"seconds": 0}, {"seconds": 12 * 3600 + 1}, {"label": "x" * 61, "seconds": 5}):
            assert (
                await api.post(PATH + "/timers", json=bad, headers=key(hall))
            ).status_code == 422

        view = await api.get(PATH, params=WEEK, headers=key(hall))
        assert [t["label"] for t in view.json()["timers"]] == ["Timer", "Pasta"]
        assert view.json()["timers"][1]["ends_at"] == pasta.json()["ends_at"]
        assert (await api.get(PATH, params=WEEK, headers=key(theirs))).json()["timers"] == []

        # Another household can't stop it; stopping twice is fine.
        stop = PATH + f"/timers/{pasta.json()['id']}"
        assert (await api.delete(stop, headers=key(theirs))).status_code == 204
        assert len((await api.get(PATH, params=WEEK, headers=key(hall))).json()["timers"]) == 2
        assert (await api.delete(stop, headers=key(kitchen))).status_code == 204
        assert (await api.delete(stop, headers=key(kitchen))).status_code == 204
        # The screen's quick check sees the stop at once.
        quick = await api.get(PATH + "/timers", headers=key(hall))
        assert [t["label"] for t in quick.json()] == ["Timer"]
        assert quick.headers["cache-control"] == "no-store"
        assert (await api.get(PATH + "/timers", headers=key(theirs))).json() == []
        assert (await api.get(PATH + "/timers")).status_code == 401

        # A finished timer keeps ringing until stopped, then drops off after 30 minutes.
        now[0] = start + timedelta(minutes=20)
        left = (await api.get(PATH, params=WEEK, headers=key(kitchen))).json()["timers"]
        assert [t["label"] for t in left] == ["Timer"]
        now[0] = start + timedelta(minutes=32)
        assert (await api.get(PATH, params=WEEK, headers=key(kitchen))).json()["timers"] == []

        for _ in range(8):
            await api.post(PATH + "/timers", json={"seconds": 60}, headers=key(kitchen))
        ninth = await api.post(PATH + "/timers", json={"seconds": 60}, headers=key(kitchen))
        assert ninth.status_code == 422 and "8 timers" in ninth.json()["detail"]


@pytest.mark.asyncio
async def test_oma_starts_and_stops_timers_by_text_after_yes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, 30, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    reminders = HouseholdReminders(factory, clock=Clock(start))
    timers = HouseholdTimers(factory, clock=Clock(start))
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    begin, end = StartTimer(reminders, timers), StopTimer(reminders, timers)

    for bad in ({"minutes": 0}, {"minutes": 721}, {"minutes": "soon"}):
        with pytest.raises(OwnerChangeRefusedError, match="how long"):
            await begin.prepare(business, {"label": "Pasta", **bad})
    plan = await begin.prepare(business, {"label": "Pasta", "minutes": 9.5})
    assert plan.summary == 'Start a 9 minutes 30 seconds "Pasta" timer on the counter screen?'
    assert await timers.running(business_id) == []  # nothing until YES
    said = await begin.apply(business, plan.arguments)
    assert said == (
        '"Pasta" timer started; it rings on the counter screen in 9 minutes 30 seconds, at 5:39 PM.'
    )
    hour = await begin.prepare(business, {"label": "Roast", "minutes": 90})
    assert hour.summary.startswith("Start a 1 hour 30 minutes")
    await begin.apply(business, hour.arguments)

    with pytest.raises(OwnerChangeRefusedError, match="No timer"):
        await end.prepare(business, {"label": "eggs"})
    stop = await end.prepare(business, {"label": "pasta"})
    assert stop.summary == 'Stop the "Pasta" timer?'
    assert await end.apply(business, stop.arguments) == 'Stopped the "Pasta" timer.'
    assert [t.label for t in await timers.running(business_id)] == ["Roast"]
    every = await end.prepare(business, {})
    assert every.summary == 'Stop the "Roast" timer?'


@pytest.mark.asyncio
async def test_timers_start_and_stop_at_once_with_undo_but_a_pilot_family_says_yes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 17, 30, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    timers = HouseholdTimers(factory, clock=clock)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    begin, end = StartTimer(reminders, timers), StopTimer(reminders, timers)
    assert await begin.instant(business) is True
    assert await end.instant(business) is True

    plan = await begin.prepare(business, {"label": "Pasta", "minutes": 9})
    said, made = await begin.apply_now(business, plan.arguments)
    assert said == (
        '"Pasta" timer started; it rings on the counter screen in 9 minutes, at 5:39 PM.'
    )
    assert await begin.undo(business, made) == 'Stopped the "Pasta" timer.'
    assert await timers.running(business_id) == []
    assert await begin.undo(business, made) == '"Pasta" had stopped already.'

    await begin.apply_now(business, plan.arguments)
    clock.advance(timedelta(minutes=5))
    stop = await end.prepare(business, {"label": "pasta"})
    said, made = await end.apply_now(business, stop.arguments)
    assert said == 'Stopped the "Pasta" timer.'
    assert await timers.running(business_id) == []
    assert await end.undo(business, made) == 'Started "Pasta" (4 minutes left) again.'
    [again] = await timers.running(business_id)
    assert (again.label, again.ends_at) == ("Pasta", datetime(2026, 12, 1, 17, 39, tzinfo=LA))
    assert await end.apply_now(business, stop.arguments) == (
        "Those timers had already stopped.",
        [],
    )

    # Stopped at once, so a name stops that timer only, or asks which.
    await timers.stop(business_id, again.id)
    for label in ("Pasta", "Pasta sauce", "Pasta water"):
        await begin.apply_now(business, {"label": label, "seconds": 600})
    stop = await end.prepare(business, {"label": "pasta"})
    assert stop.summary == 'Stop the "Pasta" timer?'
    await end.apply_now(business, stop.arguments)
    with pytest.raises(OwnerChangeRefusedError, match="Which one: Pasta sauce or Pasta water"):
        await end.prepare(business, {"label": "pasta"})
    pilot = StopTimer(reminders, timers, narrow=False)
    listed = await pilot.prepare(business, {"label": "pasta"})
    assert listed.summary == 'Stop the "Pasta sauce", "Pasta water" timers?'

    # A name that says timer doesn't get the word twice.
    said, _ = await begin.apply_now(business, {"label": "Kitchen timer", "seconds": 60})
    assert said.startswith(
        '"Kitchen timer" started; it rings on the counter screen in 1 minute, at '
    )
    kitchen = await end.prepare(business, {"label": "kitchen"})
    assert kitchen.summary == 'Stop the "Kitchen timer"?'
    assert (await end.apply_now(business, kitchen.arguments))[0] == 'Stopped the "Kitchen timer".'
    assert (await end.prepare(business, {})).summary == listed.summary

    for tool in (begin, end):
        assert await _PilotWords(tool).instant(business) is False
    await reminders.set_ask_yes(business_id, on=True)
    assert await begin.instant(business) is False


async def _people(factory: async_sessionmaker[AsyncSession], start: datetime) -> tuple[Any, ...]:
    business_id, ids = await _household(factory, Clock(start))
    async with factory() as session, session.begin():
        await session.execute(
            update(HouseholdMemberRecord)
            .where(HouseholdMemberRecord.resource_id == ids["Murphy"])
            .values(does_chores=False)
        )
    reminders = HouseholdReminders(factory, clock=Clock(start))
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    return business_id, ids, reminders


class Failing:
    def __init__(self) -> None:
        self.tries = 0

    async def send(self, business_id: UUID, phone: str, text: str, *, key: str) -> None:
        self.tries += 1
        raise RuntimeError("telnyx down")


@pytest.mark.asyncio
async def test_a_timer_texts_each_person_once_when_it_ends_even_in_quiet_hours(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 22, 30, tzinfo=LA)  # quiet hours: it still texts
    business_id, ids, reminders = await _people(factory, start)
    now = [start]
    timers = HouseholdTimers(factory, clock=lambda: now[0])

    async def phones(household: UUID) -> dict[UUID, str]:
        return {r.member_id: r.phone for r in await reminders.recipients(household) if r.member_id}

    pasta = await timers.start(
        business_id, "Pasta", 1200, by="Kitchen", text_to=[ids["Cam"], ids["Emily"]]
    )
    plain = await timers.start(business_id, "", 90, by="Kitchen", text_to=[ids["Cam"]])
    stopped = await timers.start(business_id, "Eggs", 60, by="Kitchen", text_to=[ids["Cam"]])
    screen = await timers.start(business_id, "Oven", 60, by="Kitchen")
    assert screen.label == "Oven"
    texter = Texter()

    assert await timers.send_texts(texter, phones) == 0  # nothing has ended
    await timers.stop(business_id, stopped.id)
    now[0] = start + timedelta(minutes=2)
    assert await timers.send_texts(texter, phones) == 1
    now[0] = start + timedelta(minutes=20)
    assert await timers.send_texts(texter, phones) == 1
    assert await timers.send_texts(texter, phones) == 0  # never twice
    assert [(phone, text) for _, phone, text, _ in texter.sent] == [
        (CAM_PHONE, "Timer done (1 min 30 sec)"),
        (CAM_PHONE, "Timer done: Pasta (20 min)"),
    ]  # Emily never said YES and the stopped timer sends nothing
    assert texter.sent[1][3] == f"household.timer:{pasta.id}:{ids['Cam']}"
    assert plain.label == "Timer"

    # Emily says YES later: a new timer reaches her too.
    await reminders.consent(business_id, ids["Emily"], "+19255550111", source=JOINED_SOURCE)
    await timers.start(business_id, "Tea", 60, by="Kitchen", text_to=[ids["Emily"]])
    now[0] += timedelta(minutes=1)
    assert await timers.send_texts(texter, phones) == 1
    assert texter.sent[-1][1:3] == ("+19255550111", "Timer done: Tea (1 min)")


@pytest.mark.asyncio
async def test_a_late_failed_or_capped_timer_text_is_not_sent_or_retried(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, tzinfo=LA)
    business_id, ids, reminders = await _people(factory, start)
    now = [start]
    timers = HouseholdTimers(factory, clock=lambda: now[0])

    async def phones(household: UUID) -> dict[UUID, str]:
        return {r.member_id: r.phone for r in await reminders.recipients(household) if r.member_id}

    await timers.start(business_id, "Roast", 60, by="Kitchen", text_to=[ids["Cam"]])
    now[0] = start + timedelta(minutes=12)  # the worker was down past the end
    texter = Texter()
    assert await timers.send_texts(texter, phones) == 0 and texter.sent == []

    await timers.start(business_id, "Rice", 60, by="Kitchen", text_to=[ids["Cam"]])
    now[0] += timedelta(minutes=1)
    failing = Failing()
    assert await timers.send_texts(failing, phones) == 0
    assert await timers.send_texts(failing, phones) == 0
    assert failing.tries == 1

    for left in await timers.running(business_id):
        await timers.stop(business_id, left.id)
    for n in range(TEXTS_PER_DAY):
        made = await timers.start(business_id, f"T{n}", 1, by="Kitchen", text_to=[ids["Cam"]])
        now[0] += timedelta(seconds=2)
        await timers.send_texts(texter, phones)
        await timers.stop(business_id, made.id)
    assert len(texter.sent) == TEXTS_PER_DAY - 1  # the failed one counts
    await timers.start(business_id, "One more", 1, by="Kitchen", text_to=[ids["Cam"]])
    now[0] += timedelta(seconds=2)
    assert await timers.send_texts(texter, phones) == 0


@pytest.mark.asyncio
async def test_the_screen_asks_who_a_timer_is_for_only_when_timer_texts_are_on(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, tzinfo=LA)
    business_id, ids, reminders = await _people(factory, start)
    timers = HouseholdTimers(factory, clock=lambda: start)
    links = HouseholdDisplayLinks(factory, clock=Clock(start))
    kitchen = await links.issue(business_id, "Kitchen")
    auth = {"Authorization": f"Bearer {kitchen.token}"}
    for on in (False, True):
        app = FastAPI()
        app.include_router(
            create_household_display_router(
                links, HouseholdCalendar(factory, clock=Clock(start)),
                HouseholdChores(factory, clock=Clock(start)), timers=timers,
                reminders=reminders, timer_texts=on, clock=lambda: start,
            )
        )  # fmt: skip
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api"
        ) as api:
            people = (await api.get(PATH, params=WEEK, headers=auth)).json()["timer_people"]
            body = {
                "label": "Pasta",
                "seconds": 60,
                "text_to": [str(ids["Cam"]), str(ids["Emily"])],
            }
            made = (await api.post(PATH + "/timers", json=body, headers=auth)).json()
        if not on:
            assert people == [] and made["texts"] == []
        else:
            assert [(p["name"], p["texts"]) for p in people] == [("Cam", True), ("Emily", False)]
            assert made["texts"] == ["Cam"]  # Emily hasn't said YES
    async with factory() as session:
        chosen = (await session.scalars(select(HouseholdTimerTextRecord.member_id))).all()
    assert chosen == [ids["Cam"]]


@pytest.mark.asyncio
async def test_oma_texts_the_people_a_timer_is_for_and_says_who_wont_get_one(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, 30, tzinfo=LA)
    business_id, ids, reminders = await _people(factory, start)
    timers = HouseholdTimers(factory, clock=Clock(start))
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    off, on = StartTimer(reminders, timers), StartTimer(reminders, timers, texts=True)

    plan = await off.prepare(business, {"label": "Pasta", "minutes": 20, "for": "Cam"})
    assert plan.summary.endswith(
        "counter screen? Timer texts are off, so it only rings on the screen."
    )
    assert "text_to" not in plan.arguments

    both = await on.prepare(business, {"label": "Pasta", "minutes": 20, "for": "both of us"})
    assert both.summary == (
        'Start a 20 minutes "Pasta" timer on the counter screen, and text Cam when it ends? '
        "Emily hasn't said YES to Oma's texts, so no text for them."
    )
    said = await on.apply(business, both.arguments)
    assert (
        said
        == '"Pasta" timer started; it rings on the counter screen in 20 minutes, at 5:50 PM and '
        "texts Cam then."
        " Emily hasn't said YES to Oma's texts, so no text for them."
    )
    stop = StopTimer(reminders, timers)
    plan = await stop.prepare(business, {"label": "Pasta"})
    _, left = await stop.apply_now(business, plan.arguments)
    await stop.undo(business, left)
    (again,) = await timers.running(business_id)
    assert await timers.texts_to(again.id) == [ids["Cam"]]  # undo keeps who it texts
    token = SENDER.set(ids["Cam"])
    try:
        me = await on.prepare(business, {"minutes": 5, "for": "me"})
    finally:
        SENDER.reset(token)
    assert me.arguments["text_to"] == [str(ids["Cam"])]
    with pytest.raises(OwnerChangeRefusedError, match="No one"):
        await on.prepare(business, {"minutes": 5, "for": "Grandpa"})
    plain = await on.prepare(business, {"label": "Pasta", "minutes": 9.5})
    assert plain.summary == 'Start a 9 minutes 30 seconds "Pasta" timer on the counter screen?'
