import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.application.owner_assistant import _just_asked
from gvas.composition.household_tools import (
    AddChore,
    AddEvent,
    HouseholdAwareAnswering,
    MoveReminder,
    _say_span,
    plain_text,
    without_name,
)
from gvas.composition.production import (
    ProductionConfigurationError,
    _require_separate_household_numbers,
)
from gvas.domain.identifiers import BusinessId
from gvas.domain.messages import ConversationRef
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.infrastructure.household_google import (
    ADD_EVENTS_SCOPE,
    HOUSEHOLD_SCOPES,
    HouseholdEventsUnavailableError,
    HouseholdEventWriter,
)
from gvas.infrastructure.models import (
    Conversation,
    InboundMessage,
    OutboundMessage,
    OwnerChannelEndpoint,
)
from gvas.infrastructure.telnyx.config import TelnyxSettings
from gvas.infrastructure.telnyx.delivery import (
    InMemoryTelnyxDeliveryLedger,
    TelnyxRoutingError,
    TelnyxSendRequest,
    TelnyxSendResult,
)
from gvas.infrastructure.telnyx.household_text import TelnyxHouseholdTexter
from gvas.infrastructure.telnyx.installations import TelnyxInstallation
from gvas.scheduling.core.records import SchedulingExternalLinkRecord
from gvas.scheduling.core.sync import event_links_due
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.records import (
    HouseholdReminderRecord,
    HouseholdReminderSendRecord,
)
from gvas.scheduling.household.reminders import HouseholdReminders, ReminderError, fold_name
from scheduling_fixtures import Clock, seed_business

LA = ZoneInfo("America/Los_Angeles")
CAM = "+19255550100"
GUS_NUMBER, MOM_NUMBER = "+19255550191", "+18885550192"


class FakeEvents:
    def __init__(self) -> None:
        self.deleted: list[dict[str, Any]] = []
        self.added: list[dict[str, Any]] = []

    async def add(self, business_id: UUID, **event: Any) -> None:
        self.added.append({"business_id": business_id, **event})

    async def delete(self, business_id: UUID, **event: Any) -> None:
        self.deleted.append(event)


def _household() -> Any:
    return SimpleNamespace(business_id=uuid4(), timezone="America/Los_Angeles")


@pytest.mark.asyncio
async def test_add_event_proposes_then_adds_once_confirmed() -> None:
    events, business = FakeEvents(), _household()

    async def pacific(_: UUID) -> ZoneInfo:
        return LA

    tool = AddEvent(events, pacific)
    plan = await tool.prepare(
        business, {"title": "Vet for Murphy", "start": "2026-12-05T15:00", "end": None}
    )
    assert (
        plan.summary
        == 'Add "Vet for Murphy" to the Family calendar, Sat Dec 5, 3:00 PM to 4:00 PM?'
    )
    assert events.added == []
    assert (
        await tool.apply(business, plan.arguments)
        == 'Added "Vet for Murphy" to the Family calendar, Sat Dec 5, 3:00 PM to 4:00 PM.'
    )
    [added] = events.added
    assert added["start"] == datetime(2026, 12, 5, 15, tzinfo=LA)
    assert added["end"] == datetime(2026, 12, 5, 16, tzinfo=LA)
    assert added["event_id"] == UUID(str(plan.arguments["event"]))

    trip = await tool.prepare(
        business, {"title": "Vacation: Tahoe", "start": "2026-12-26", "end": "2026-12-28"}
    )
    assert trip.summary.endswith("Sat Dec 26 to Mon Dec 28, all day?")
    await tool.apply(business, trip.arguments)
    assert (events.added[1]["start"], events.added[1]["end"]) == (
        date(2026, 12, 26), date(2026, 12, 29),
    )  # fmt: skip
    one = await tool.prepare(
        business, {"title": "Working", "start": "2026-12-25", "end": "2026-12-25"}
    )
    assert one.summary.endswith("Fri Dec 25, all day?")

    for bad in ({"title": "", "start": "2026-12-05T15:00"},
                {"title": "x", "start": "2026-12-05T15:00", "end": "2026-12-05T14:00"},
                {"title": "x", "start": "soon"}):  # fmt: skip
        with pytest.raises(OwnerChangeRefusedError):
            await tool.prepare(business, bad)
    with pytest.raises(OwnerChangeRefusedError, match="isn't set up"):
        await AddEvent(None, pacific).prepare(business, {"title": "x", "start": "2026-12-05"})


@pytest.mark.asyncio
async def test_add_event_for_a_person_goes_on_their_calendar(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id = await seed_business(factory, "household")
    calendar = HouseholdCalendar(factory, clock=clock)
    cam = await calendar.add_member(business_id, name="Cam", time_zone="America/Los_Angeles")
    emily = await calendar.add_member(business_id, name="Emily", time_zone="America/Los_Angeles")
    await calendar.add_member(
        business_id, name="Family", time_zone="America/Los_Angeles", is_group=True
    )
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.set_aliases(business_id, cam, ["Cameron"])
    await reminders.set_text_events(business_id, emily, on=False)
    events = FakeEvents()

    async def pacific(_: UUID) -> ZoneInfo:
        return LA

    tool = AddEvent(events, pacific, reminders.event_calendar)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    dentist = {"title": "Dentist", "start": "2026-12-08T14:00", "end": None}
    plan = await tool.prepare(business, {**dentist, "about": "cameron"})
    assert plan.summary == 'Add "Dentist" to Cam\'s calendar, Tue Dec 8, 2:00 PM to 3:00 PM?'
    assert (
        await tool.apply(business, plan.arguments)
        == 'Added "Dentist" to Cam\'s calendar, Tue Dec 8, 2:00 PM to 3:00 PM.'
    )
    assert events.added[-1]["member_id"] == cam

    for about in (None, "family", "Family"):
        plan = await tool.prepare(business, {**dentist, "about": about})
        assert plan.summary.startswith('Add "Dentist" to the Family calendar,')
        await tool.apply(business, plan.arguments)
        assert events.added[-1]["member_id"] is None

    plan = await tool.prepare(business, {**dentist, "about": "Emily"})
    assert "the Family calendar (Emily's isn't connected yet)" in plan.summary
    assert await tool.apply(business, plan.arguments) == (
        'Added "Dentist" to the Family calendar, Tue Dec 8, 2:00 PM to 3:00 PM.'
    )
    assert events.added[-1]["member_id"] is None
    # Never Emily's own calendar, even with it on in her settings.
    await reminders.set_text_events(business_id, emily, on=True)
    plan = await tool.prepare(business, {**dentist, "about": "Emily"})
    assert "the Family calendar (Emily's isn't connected yet)" in plan.summary

    chores = HouseholdChores(factory, clock=clock)
    flyer = AddEvent(events, pacific, reminders.event_calendar, todo=AddChore(reminders, chores))
    plan = await flyer.prepare(
        business, {**dentist, "title": "Maya's birthday party",
                   "location": "45 Oak Street, Springfield", "rsvp": "2030-12-14",
                   "notes": " Bring a  swimsuit "}
    )  # fmt: skip
    assert plan.summary.endswith(
        '2:00 PM to 3:00 PM, at 45 Oak Street, Springfield, note "Bring a swimsuit"?'
    )
    assert await flyer.apply(business, plan.arguments) == (
        'Added "Maya\'s birthday party" to the Family calendar, Tue Dec 8, 2:00 PM to 3:00 PM, '
        "at 45 Oak Street, Springfield."
    )
    assert events.added[-1]["location"] == "45 Oak Street, Springfield"
    assert events.added[-1]["title"] == "Maya's birthday party"
    assert events.added[-1]["description"] == "Bring a swimsuit"
    offered = await flyer.follow_up(business, plan.arguments)
    assert offered is not None
    assert offered[0] == "change_add_chore"
    assert offered[1].summary == "Also remind you to RSVP by Sat Dec 14?"
    await AddChore(reminders, chores).apply(business, offered[1].arguments)
    [todo] = [c for c in await chores.board(business_id, LA) if c.text.startswith("RSVP")]
    assert (todo.text, todo.due_on) == ("RSVP for Maya's birthday party", date(2030, 12, 14))
    party = await flyer.prepare(business, {**dentist, "about": "everyone", "rsvp": "2030-12-14"})
    offered = await flyer.follow_up(business, party.arguments)
    assert offered is not None and offered[0] == "change_add_chore"
    plain = await flyer.prepare(business, dentist)
    assert await flyer.follow_up(business, plain.arguments) is None


@pytest.mark.asyncio
async def test_event_writer_adds_to_the_family_calendar_only(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id = await seed_business(factory, "household")
    calendar = HouseholdCalendar(factory, clock=clock)
    cam = await calendar.add_member(business_id, name="Cam", time_zone="America/Los_Angeles")
    family = await calendar.add_member(
        business_id, name="Family", time_zone="America/Los_Angeles", is_group=True
    )
    seen: list[httpx.Request] = []
    status = {"code": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status["code"], json={})

    async def token(ref: str) -> str:
        return "access"

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        writer = HouseholdEventWriter(client, factory, token)
        event_id = uuid4()
        start = datetime(2026, 12, 5, 15, tzinfo=LA)
        with pytest.raises(HouseholdEventsUnavailableError, match="Sign the family account"):
            await writer.add(business_id, event_id=event_id, title="Vet", start=start,
                             end=start, time_zone="America/Los_Angeles")  # fmt: skip
        async with factory() as session, session.begin():
            session.add(
                SchedulingExternalLinkRecord(
                    id=family, business_id=business_id, resource_id=family, provider="google",
                    read_busy=False, write_events=False, read_events=True,
                    read_calendar_id="family@group.calendar.google.com",
                    credentials_ref=str(family), status="active", created_at=clock(),
                )
            )  # fmt: skip
        await writer.add(business_id, event_id=event_id, title="Vet", start=start,
                         end=start, time_zone="America/Los_Angeles")  # fmt: skip
        [request] = seen
        assert "family%40group.calendar.google.com/events" in str(request.url)
        # The screen shows it at once; Google's copy replaces it next round.
        shown = await HouseholdCalendar(factory).view(
            business_id, start.date(), start.date() + timedelta(days=1)
        )
        assert [e.title for e in shown.events] == ["Vet"]
        await writer.add(
            business_id,
            event_id=event_id,
            title="Vet",
            start=start,
            end=start,
            time_zone="America/Los_Angeles",
        )  # a retry: still one
        shown = await HouseholdCalendar(factory).view(
            business_id, start.date(), start.date() + timedelta(days=1)
        )
        assert [e.title for e in shown.events] == ["Vet"]
        await writer.delete(business_id, event_id=event_id, member_id=None)  # Undo: off at once
        shown = await HouseholdCalendar(factory).view(
            business_id, start.date(), start.date() + timedelta(days=1)
        )
        assert shown.events == []
        del seen[-2:]
        async with factory() as session, session.begin():
            link = await session.get(SchedulingExternalLinkRecord, family)
            assert link is not None and link.sync_requested_at is not None
            link.last_sync_at = datetime.now(UTC)
        assert family not in await event_links_due(factory, timedelta(minutes=5))
        await writer.add(business_id, event_id=uuid4(), title="Bath", start=start,
                         end=start, time_zone="America/Los_Angeles")  # fmt: skip
        assert family in await event_links_due(factory, timedelta(minutes=5))
        seen.pop()
        with pytest.raises(HouseholdEventsUnavailableError, match="Sign the family account"):
            await writer.add(business_id, event_id=uuid4(), title="Vet", start=start, end=start,
                             time_zone="America/Los_Angeles", member_id=cam)  # fmt: skip
        with pytest.raises(HouseholdEventsUnavailableError, match="isn't in this household"):
            await writer.add(business_id, event_id=uuid4(), title="Vet", start=start, end=start,
                             time_zone="America/Los_Angeles", member_id=uuid4())  # fmt: skip
        async with factory() as session, session.begin():
            session.add(
                SchedulingExternalLinkRecord(
                    id=cam, business_id=business_id, resource_id=cam, provider="google",
                    read_busy=False, write_events=False, read_events=True,
                    read_calendar_id="cam@group.calendar.google.com",
                    credentials_ref=str(cam), status="active", created_at=clock(),
                )
            )  # fmt: skip
        await writer.add(business_id, event_id=uuid4(), title="Gym", start=start, end=start,
                         time_zone="America/Los_Angeles", member_id=cam)  # fmt: skip
        assert "cam%40group.calendar.google.com/events" in str(seen[-1].url)
        seen[:] = [request]
        body = json.loads(request.content)
        assert body["summary"] == "Vet" and body["id"] == "gv" + event_id.hex
        assert body["start"] == {"dateTime": start.isoformat(), "timeZone": "America/Los_Angeles"}
        status["code"] = 409  # the same add, retried
        await writer.add(business_id, event_id=event_id, title="Vet", start=start,
                         end=start, time_zone="America/Los_Angeles")  # fmt: skip
        status["code"] = 403
        with pytest.raises(HouseholdEventsUnavailableError, match="allow adding events"):
            await writer.add(business_id, event_id=uuid4(), title="Vet", start=start,
                             end=start, time_zone="America/Los_Angeles")  # fmt: skip


def test_connect_asks_for_adding_events_but_needs_only_reading() -> None:
    assert ADD_EVENTS_SCOPE not in HOUSEHOLD_SCOPES
    assert ADD_EVENTS_SCOPE.endswith("calendar.events.owned")


class Sender:
    def __init__(self) -> None:
        self.sent: list[TelnyxSendRequest] = []

    async def send_message(self, request: TelnyxSendRequest) -> TelnyxSendResult:
        self.sent.append(request)
        return TelnyxSendResult(message_id=f"m{len(self.sent)}")


@pytest.mark.asyncio
async def test_reminder_texts_go_only_to_phones_allowed_on_the_household_number() -> None:
    household = uuid4()
    sender = Sender()
    texter = TelnyxHouseholdTexter(
        sender,
        (
            TelnyxInstallation(
                business_id=BusinessId(household),
                telnyx_number=MOM_NUMBER,
                owner_numbers=frozenset({CAM}),
            ),
        ),  # fmt: skip
        InMemoryTelnyxDeliveryLedger(),
    )
    await texter.send(household, CAM, "Reminder: trash", key="k1")
    await texter.send(household, CAM, "Reminder: trash", key="k1")
    [sent] = sender.sent
    assert (sent.from_number, sent.to_number) == (MOM_NUMBER, CAM)
    with pytest.raises(TelnyxRoutingError):
        await texter.send(household, "+14155550123", "Reminder: trash", key="k2")
    with pytest.raises(TelnyxRoutingError):
        await texter.send(uuid4(), CAM, "Reminder: trash", key="k3")


def test_household_numbers_must_stay_apart_from_the_business_numbers() -> None:
    gus, home = uuid4(), uuid4()

    def settings(household: str = "") -> TelnyxSettings:
        return TelnyxSettings(
            public_key="k", api_key="a", installations=f"{CAM}={gus}:{GUS_NUMBER}",
            household_installations=household,
        )  # fmt: skip

    _require_separate_household_numbers(settings())
    _require_separate_household_numbers(settings(f"{CAM}={home}:{MOM_NUMBER}"))
    for clash in (f"{CAM}={home}:{GUS_NUMBER}", f"{CAM}={gus}:{MOM_NUMBER}", "nonsense"):
        with pytest.raises(ProductionConfigurationError):
            _require_separate_household_numbers(settings(clash))


class Says:
    def __init__(self, name: str) -> None:
        self.name = name

    async def answer(self, business_id: Any, text: str, history: Any = (), *,
                     conversation_ref: str = "") -> str:  # fmt: skip
        return self.name


@pytest.mark.asyncio
async def test_households_get_mom_bot_and_businesses_keep_gus(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business = await seed_business(factory, "plumber")
    household = await seed_business(factory, "household")
    await HouseholdCalendar(factory, clock=Clock()).add_member(
        household, name="Cam", time_zone="America/Los_Angeles"
    )
    router = HouseholdAwareAnswering(Says("gus"), Says("mom bot"), factory)
    assert await router.answer(BusinessId(business), "hi") == "gus"
    assert await router.answer(BusinessId(household), "hi") == "mom bot"
    assert UTC


def test_oma_in_front_of_a_text_is_just_her_name() -> None:
    assert without_name("Oma, remind me to take out the trash") == "remind me to take out the trash"
    assert without_name("Hey Oma, who has trash this week") == "who has trash this week"
    assert without_name("hey oma yes") == "yes"
    assert without_name("OMA: YES") == "YES"
    assert without_name("Oma") == "Oma"
    assert without_name("Omaha trip Friday") == "Omaha trip Friday"
    assert without_name("Ask Oma later") == "Ask Oma later"
    assert without_name("Oma's flight Friday?") == "Oma's flight Friday?"
    assert without_name("Oma’s birthday") == "Oma’s birthday"


class Recorder:
    def __init__(self) -> None:
        self.history: Any = None

    async def answer(self, business_id: Any, text: str, history: Any = (), *,
                     conversation_ref: str = "") -> str:  # fmt: skip
        self.history = history
        return "ok"


@pytest.mark.asyncio
async def test_mom_bot_sees_the_last_few_texts_of_its_thread(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    household = await seed_business(factory, "household")
    await HouseholdCalendar(factory, clock=clock).add_member(
        household, name="Cam", time_zone="America/Los_Angeles"
    )
    endpoint, mine, other = uuid4(), uuid4(), uuid4()
    now = clock()

    def text(words: str) -> list[Any]:
        return [{"kind": "text", "text": words}]

    async with factory() as session, session.begin():
        session.add(OwnerChannelEndpoint(id=endpoint, business_id=household,
                                         source_namespace="test", external_endpoint_id="e",
                                         routing={}))  # fmt: skip
        await session.flush()
        for conversation, external in ((mine, CAM), (other, "+14155550123")):
            session.add(Conversation(id=conversation, business_id=household,
                                     endpoint_id=endpoint, external_conversation_id=external,
                                     routing={}))  # fmt: skip
        await session.flush()
        said = (
            (mine, "old news", "old reply", timedelta(hours=3)),
            (mine, "every Wed 6 PM remind me trash", 'Remind you "trash"?', timedelta(minutes=5)),
            (mine, "Yes", 'Done: I\'ll remind you "trash".', timedelta(minutes=4)),
            (other, "someone else", "their reply", timedelta(minutes=3)),
            (mine, "When?", None, timedelta(0)),
        )  # fmt: skip
        for n, (conversation, words, reply, ago) in enumerate(said):
            inbound = uuid4()
            session.add(InboundMessage(id=inbound, business_id=household, endpoint_id=endpoint,
                                       conversation_id=conversation, message_key=f"m{n}",
                                       sender_external_id=CAM, sender_role="owner",
                                       received_at=now - ago, parts=text(words),
                                       routing={}))  # fmt: skip
            await session.flush()
            if reply:
                session.add(OutboundMessage(business_id=household, conversation_id=conversation,
                                            inbound_message_id=inbound, parts=text(reply),
                                            status="delivered",
                                            correlation_id=f"r{n}"))  # fmt: skip
    reminders = HouseholdReminders(factory, clock=clock)
    cam = await reminders.member_id(household, "Cam")
    assert cam is not None
    with pytest.raises(ReminderError):
        await reminders.member_id(household, "Cameron")
    assert await reminders.set_aliases(household, cam, ["Cameron", " cameron", "Dad"]) == (
        "Cameron, Dad"
    )
    assert await reminders.member_id(household, "CAMERON") == cam
    assert await reminders.member_id(household, "dad.") == cam
    assert await reminders.add_alias(household, cam, "Cam-Cam") == "Cameron, Dad, Cam-Cam"
    assert await reminders.member_id(household, "cam cam") == cam
    with pytest.raises(ReminderError):
        await reminders.add_alias(household, uuid4(), "dad")
    assert ("Cam", ["Cameron", "Dad", "Cam-Cam"]) in await reminders.people(household)
    emily = await HouseholdCalendar(factory, clock=clock).add_member(
        household, name="Emily", time_zone="America/Los_Angeles"
    )
    with pytest.raises(ReminderError, match="Cam already goes by"):
        await reminders.set_aliases(household, emily, ["Em", "cameron"])
    with pytest.raises(ReminderError, match="Cam already goes by"):
        await reminders.add_alias(household, emily, "CAM")
    trash = await reminders.add(household, title="trash", repeat="weekly", zone=LA,
                                member_id=cam, due_at=now + timedelta(days=1))  # fmt: skip
    async with factory() as session, session.begin():
        session.add(HouseholdReminderSendRecord(reminder_id=trash, due_at=now,
                                                claimed_at=now - timedelta(minutes=2)))  # fmt: skip
    mom_bot, gus = Recorder(), Recorder()
    router = HouseholdAwareAnswering(gus, mom_bot, factory, clock=clock)
    ref = str(ConversationRef(business_id=BusinessId(household), external_conversation_id=CAM))
    await router.answer(BusinessId(household), "When?", conversation_ref=ref)
    assert mom_bot.history == (
        ("user", "every Wed 6 PM remind me trash"),
        ("assistant", 'Remind you "trash"?'),
        ("user", "Yes"),
        ("assistant", 'Done: I\'ll remind you "trash".'),
        ("assistant", "Reminder: trash (Cam)"),
    )
    await router.answer(BusinessId(household), "When?", conversation_ref="unknown")
    assert mom_bot.history == ()


@pytest.mark.asyncio
async def test_move_reminder_proposes_then_moves_it(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    household = await seed_business(factory, "household")
    await HouseholdCalendar(factory, clock=clock).add_member(
        household, name="Cam", time_zone="America/Los_Angeles"
    )
    reminders = HouseholdReminders(factory, clock=clock)
    reminder = await reminders.add(household, title="trash", repeat="weekly", zone=LA,
                                   due_at=datetime(2026, 12, 9, 18, tzinfo=LA))  # fmt: skip
    business: Any = SimpleNamespace(business_id=household, timezone="America/Los_Angeles")
    tool = MoveReminder(reminders)
    plan = await tool.prepare(business, {"reminder_id": str(reminder), "when": "2026-12-09T19:00"})
    assert plan.summary == 'Move the reminder "trash" to Wed Dec 9, 7:00 PM, every week?'
    assert (await reminders.get(household, reminder)).due_at == datetime(2026, 12, 9, 18, tzinfo=LA)  # type: ignore[union-attr]
    assert await tool.apply(business, plan.arguments) == 'Moved the reminder "trash".'
    assert (await reminders.get(household, reminder)).due_at == datetime(2026, 12, 9, 19, tzinfo=LA)  # type: ignore[union-attr]
    with pytest.raises(OwnerChangeRefusedError, match="can't find"):
        await tool.prepare(business, {"reminder_id": str(uuid4()), "when": "2026-12-09T19:00"})
    await reminders.cancel(household, reminder)
    with pytest.raises(OwnerChangeRefusedError, match="already stopped"):
        await tool.apply(business, plan.arguments)


@pytest.mark.asyncio
async def test_moving_a_monthly_reminders_time_keeps_its_day(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    household = await seed_business(factory, "household")
    await HouseholdCalendar(factory, clock=clock).add_member(
        household, name="Cam", time_zone="America/Los_Angeles"
    )
    reminders = HouseholdReminders(factory, clock=clock)
    rent = await reminders.add(household, title="rent", repeat="monthly", zone=LA,
                               due_at=datetime(2027, 1, 31, 9, tzinfo=LA))  # fmt: skip
    async with factory() as session, session.begin():
        row = await session.get(HouseholdReminderRecord, rent)
        assert row is not None
        row.due_at = datetime(2027, 2, 28, 9, tzinfo=LA)
    assert await reminders.move(household, rent, due_at=datetime(2027, 2, 28, 19, tzinfo=LA),
                                zone=LA)  # fmt: skip
    async with factory() as session:
        row = await session.get(HouseholdReminderRecord, rent)
        assert row is not None and row.anchor_day == 31
    await reminders.move(household, rent, due_at=datetime(2027, 3, 5, 19, tzinfo=LA), zone=LA)
    async with factory() as session:
        row = await session.get(HouseholdReminderRecord, rent)
        assert row is not None and row.anchor_day == 5


def test_calendar_spans_and_plain_text() -> None:
    assert _say_span(date(2026, 12, 6), date(2026, 12, 13), LA) == (
        "Sun Dec 6 through Sat Dec 12, all day"
    )
    assert _say_span(date(2026, 12, 6), date(2026, 12, 7), LA) == "Sun Dec 6, all day"
    start = datetime(2026, 12, 10, 9, tzinfo=LA)
    assert _say_span(start, datetime(2026, 12, 10, 10, tzinfo=LA), LA) == (
        "Thu Dec 10, 9:00 AM to 10:00 AM"
    )
    assert plain_text("Sure\u2014what day? It\u2019s Dec 6\u201312 \u201cWorking\u201d") == (
        'Sure, what day? It\'s Dec 6 to 12 "Working"'
    )
    assert plain_text("about \u2014 an event") == "about, an event"


def test_a_bare_yes_answers_a_question_only() -> None:
    assert _just_asked((("user", "todo for cameron"), ("assistant", "Did you mean Cam?")))
    assert not _just_asked((("assistant", "Done: added it."),))
    assert not _just_asked(())


def test_names_fold_case_spaces_and_punctuation() -> None:
    assert fold_name(" Em. ") == fold_name("em") == "em"
    assert fold_name("Cam-Cam") == fold_name("cam cam")


@pytest.mark.asyncio
async def test_with_yes_off_an_added_event_is_made_at_once_and_undo_deletes_it() -> None:
    events, business = FakeEvents(), _household()

    async def pacific(_: UUID) -> ZoneInfo:
        return LA

    async def no_yes(_: UUID) -> bool:
        return False

    assert await AddEvent(events, pacific).instant(business) is False  # no setting: asks YES
    tool = AddEvent(events, pacific, asks_yes=no_yes)
    assert await tool.instant(business) is True
    plan = await tool.prepare(business, {"title": "Vet", "start": "2026-12-05T15:00"})
    said, made = await tool.apply_now(business, plan.arguments)
    assert said == 'Added "Vet" to the Family calendar, Sat Dec 5, 3:00 PM to 4:00 PM.'
    assert await tool.undo(business, made) == "Took that event off the calendar."
    assert events.deleted == [{"event_id": UUID(str(plan.arguments["event"])), "member_id": None}]


def test_every_small_change_has_its_own_undo() -> None:
    from gvas.composition.household_tools import (
        AddChore,
        AddDaySticker,
        AddGroceries,
        AddReminder,
        AddSticker,
        PinCard,
        SetYearlySticker,
        _Small,
    )

    for tool in (
        AddReminder, AddChore, AddGroceries, AddSticker, AddDaySticker, SetYearlySticker,
        PinCard, AddEvent,
    ):  # fmt: skip
        assert tool.undo is not _Small.undo, tool
        assert tool.apply_now is not _Small.apply_now, tool
