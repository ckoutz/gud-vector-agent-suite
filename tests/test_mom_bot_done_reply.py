from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import HouseholdAwareAnswering
from gvas.domain.identifiers import BusinessId
from gvas.domain.messages import ConversationRef
from gvas.infrastructure.models import Conversation, InboundMessage, OwnerChannelEndpoint
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.records import HouseholdReminderSendRecord
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import Clock, seed_business

LA = ZoneInfo("America/Los_Angeles")
CAM = "+19255550100"


class Recorder:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def answer(self, business_id: Any, text: str, history: Any = (), *,
                     conversation_ref: str = "") -> str:  # fmt: skip
        self.texts.append(text)
        return "ok"


async def _home(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> tuple[UUID, UUID, HouseholdReminders, str]:
    household = await seed_business(factory, "household")
    await HouseholdCalendar(factory, clock=clock).add_member(
        household, name="Cam", time_zone="America/Los_Angeles"
    )
    endpoint, conversation = uuid4(), uuid4()
    async with factory() as session, session.begin():
        session.add(OwnerChannelEndpoint(id=endpoint, business_id=household,
                                         source_namespace="test", external_endpoint_id="e",
                                         routing={}))  # fmt: skip
        await session.flush()
        session.add(Conversation(id=conversation, business_id=household, endpoint_id=endpoint,
                                 external_conversation_id=CAM, routing={}))  # fmt: skip
    ref = str(ConversationRef(business_id=BusinessId(household), external_conversation_id=CAM))
    return household, conversation, HouseholdReminders(factory, clock=clock), ref


async def _texted(
    factory: async_sessionmaker[AsyncSession], reminders: HouseholdReminders, household: UUID,
    title: str, at: datetime,
) -> UUID:  # fmt: skip
    made = await reminders.add(household, title=title, repeat="weekly", zone=LA,
                               due_at=at + timedelta(days=7))  # fmt: skip
    async with factory() as session, session.begin():
        session.add(HouseholdReminderSendRecord(reminder_id=made, due_at=at, claimed_at=at))
    return made


async def _says(
    factory: async_sessionmaker[AsyncSession], household: UUID, conversation: UUID,
    words: str, at: datetime,
) -> None:  # fmt: skip
    async with factory() as session, session.begin():
        endpoint = (await session.get(Conversation, conversation)).endpoint_id  # type: ignore[union-attr]
        session.add(InboundMessage(id=uuid4(), business_id=household, endpoint_id=endpoint,
                                   conversation_id=conversation, message_key=uuid4().hex,
                                   sender_external_id=CAM, sender_role="owner", received_at=at,
                                   parts=[{"kind": "text", "text": words}],
                                   routing={}))  # fmt: skip


@pytest.mark.asyncio
async def test_done_after_a_reminder_text_marks_that_reminder_not_a_sticky(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    household, conversation, reminders, ref = await _home(factory, clock)
    now = clock()
    trash = await _texted(factory, reminders, household, "take out the trash",
                          now - timedelta(minutes=1))  # fmt: skip
    # Said to Oma by name, as "Oma, done".
    await _says(factory, household, conversation, "Oma, done", now)
    mom_bot = Recorder()
    router = HouseholdAwareAnswering(Recorder(), mom_bot, factory, clock=clock)
    assert await router.answer(BusinessId(household), "Oma, done", conversation_ref=ref) == "ok"
    said = mom_bot.texts[-1]
    assert '"take out the trash"' in said and str(trash) in said and "change_log" in said
    assert "not a sticky" in said

    # Once it's marked done, a later "done" goes to Oma as said.
    await reminders.log(household, "take out the trash", reminder_id=trash, logged_at=now)
    await router.answer(BusinessId(household), "done with it", conversation_ref=ref)
    assert mom_bot.texts[-1] == "done with it"


@pytest.mark.asyncio
async def test_done_after_two_reminder_texts_asks_which(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    household, conversation, reminders, ref = await _home(factory, clock)
    now = clock()
    await _texted(factory, reminders, household, "take out the trash", now - timedelta(minutes=9))
    await _texted(factory, reminders, household, "water the plants", now - timedelta(minutes=2))
    await _says(factory, household, conversation, "Done", now)
    mom_bot = Recorder()
    router = HouseholdAwareAnswering(Recorder(), mom_bot, factory, clock=clock)
    assert await router.answer(BusinessId(household), "Done", conversation_ref=ref) == (
        'Which one is done: "water the plants" or "take out the trash"?'
    )
    assert mom_bot.texts == []


@pytest.mark.asyncio
async def test_done_is_left_alone_after_a_newer_text_or_an_old_reminder(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    household, conversation, reminders, ref = await _home(factory, clock)
    now = clock()
    await _texted(factory, reminders, household, "take out the trash", now - timedelta(hours=3))
    await _texted(factory, reminders, household, "water the plants", now - timedelta(minutes=9))
    await _says(factory, household, conversation, "Add milk", now - timedelta(minutes=5))
    await _says(factory, household, conversation, "Done", now)
    mom_bot = Recorder()
    router = HouseholdAwareAnswering(Recorder(), mom_bot, factory, clock=clock)
    await router.answer(BusinessId(household), "Done", conversation_ref=ref)
    # "Done shopping" isn't a bare "done" either.
    await router.answer(BusinessId(household), "Done shopping", conversation_ref=ref)
    assert mom_bot.texts == ["Done", "Done shopping"]
