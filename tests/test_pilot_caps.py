"""Pilot caps and pause: a paused family gets only the paused note and its
screen stops opening; past its month's texts only the cap note; Cameron's
household (pilot off) answers exactly as before."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from composition_fakes import (
    CustomerDeliveryFake,
    OwnerReplyFake,
    QuoteDraftingFake,
    ReportGenerationFake,
    TranscriptionFake,
    application_ports,
)
from gvas.application.unmatched_messages import UnmatchedMessageHandler
from gvas.composition import build_application
from gvas.composition.household_tools import HouseholdAwareAnswering
from gvas.composition.pilot import (
    CAP_REPLY,
    PAUSED_REPLY,
    PausedLinks,
    PilotGate,
    PilotIntents,
    pilot_gate,
)
from gvas.config import PilotSettings
from gvas.domain.identifiers import BusinessId, WorkflowIntent
from gvas.domain.intents import UNMATCHED_MESSAGE_INTENT, IntentResolution
from gvas.domain.usage import UsageKind, usage_month
from gvas.scheduling.household.display import HouseholdDisplayLinks
from scheduling_fixtures import seed_business

NOW = datetime(2026, 12, 10, 18, tzinfo=UTC)


class Says:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def answer(self, business_id: Any, text: str, history: Any = (), *,
                     conversation_ref: str = "") -> str:  # fmt: skip
        self.asked.append(text)
        return "ok"


class Ledger:
    def __init__(self) -> None:
        self.totals: dict[tuple[BusinessId, UsageKind, date], int] = {}

    async def record(self, business_id: BusinessId, kind: UsageKind, units: int, *,
                     at: datetime) -> None:  # fmt: skip
        key = (business_id, kind, usage_month(at))
        self.totals[key] = self.totals.get(key, 0) + units

    async def total(self, business_id: BusinessId, kind: UsageKind, *, month: date) -> int:
        return self.totals.get((business_id, kind, month), 0)


async def a_family(business_id: UUID) -> bool:
    return True


class Alerts:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def setup_problem(self, business_id: Any, name: str, detail: str, at: Any) -> None:
        self.sent.append(detail)


def test_with_the_pilot_off_texts_go_to_the_households_oma_untouched() -> None:
    oma = Says()
    gate = pilot_gate(
        oma,
        Ledger(),
        pilot=False,
        paused=frozenset({uuid4()}),
        per_month=1,
        alerts=None,
        now=lambda: NOW,
        is_family=a_family,
    )
    assert gate is oma


def test_the_household_application_has_no_pilot_gate(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    ports = replace(
        application_ports(
            owner_replies=OwnerReplyFake(),
            quote_drafting=QuoteDraftingFake(),
            quote_delivery=CustomerDeliveryFake(),
            transcription=TranscriptionFake({}),
            report_generation=ReportGenerationFake(),
        ),
        owner_assistant=object(),  # type: ignore[arg-type]
    )
    for pilot, gated in ((False, HouseholdAwareAnswering), (True, PilotGate)):
        application = build_application(
            replace(ports, household_pilot=pilot), session_factory=session_factory
        )
        [handler] = [
            h for h in application.router._handlers.values()
            if isinstance(h, UnmatchedMessageHandler)
        ]  # fmt: skip
        assert type(handler._assistant) is gated


def test_pilot_settings_are_off_with_no_one_paused(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GVAS_PILOT_ENABLED", "GVAS_PILOT_PAUSED", "GVAS_PILOT_MESSAGES_PER_MONTH"):
        monkeypatch.delenv(name, raising=False)
    settings = PilotSettings(_env_file=None)
    assert not settings.enabled and settings.paused_ids == frozenset()
    family, other = uuid4(), uuid4()
    monkeypatch.setenv("GVAS_PILOT_PAUSED", f" {family}, {other} ,")
    assert PilotSettings(_env_file=None).paused_ids == {family, other}


@pytest.mark.asyncio
async def test_a_paused_family_gets_only_the_paused_note() -> None:
    oma, paused, other = Says(), BusinessId(uuid4()), BusinessId(uuid4())
    gate = PilotGate(
        oma,
        Ledger(),
        is_family=a_family,
        paused=frozenset({UUID(str(paused))}),
        per_month=300,
        alerts=None,
        now=lambda: NOW,
    )
    assert await gate.answer(paused, "what's tomorrow?") == PAUSED_REPLY
    assert await gate.answer(other, "what's tomorrow?") == "ok"
    assert oma.asked == ["what's tomorrow?"]


@pytest.mark.asyncio
async def test_a_family_past_its_months_texts_gets_only_the_cap_note() -> None:
    oma, ledger, alerts = Says(), Ledger(), Alerts()
    clock = {"now": NOW}
    family, other = BusinessId(uuid4()), BusinessId(uuid4())
    gate = PilotGate(
        oma,
        ledger,
        is_family=a_family,
        paused=frozenset(),
        per_month=5,
        alerts=alerts,
        now=lambda: clock["now"],
    )
    replies = [await gate.answer(family, f"text {n}") for n in range(7)]
    assert replies == ["ok"] * 5 + [CAP_REPLY] * 2
    assert len(oma.asked) == 5
    assert alerts.sent == ["Pilot family has used 4 of its 5 Oma texts this month."]
    assert await gate.answer(other, "hi") == "ok"
    clock["now"] = NOW + timedelta(days=25)
    assert await gate.answer(family, "new month") == "ok"


@pytest.mark.asyncio
async def test_a_paused_familys_screen_stops_opening(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    paused, other = await seed_business(factory, "paused"), await seed_business(factory, "other")
    links = HouseholdDisplayLinks(factory)
    paused_key = (await links.issue(paused, "iPad")).token
    other_key = (await links.issue(other, "iPad")).token
    pilot = PausedLinks(factory, frozenset({paused}))
    assert await pilot.screen(paused_key) is None and await pilot.household(paused_key) is None
    assert await pilot.household(other_key) == other
    assert await links.household(paused_key) == paused


@pytest.mark.asyncio
async def test_a_business_on_the_pilot_is_never_capped_and_a_listed_one_is_paused() -> None:
    async def business(business_id: UUID) -> bool:
        return False

    oma, gus, listed = Says(), BusinessId(uuid4()), BusinessId(uuid4())
    gate = PilotGate(
        oma,
        Ledger(),
        is_family=business,
        paused=frozenset({UUID(str(listed))}),
        per_month=1,
        alerts=None,
        now=lambda: NOW,
    )
    assert [await gate.answer(gus, "hi") for _ in range(3)] == ["ok"] * 3
    assert await gate.answer(listed, "hi") == PAUSED_REPLY


class Booking:
    async def resolve(self, message: Any) -> IntentResolution:
        return IntentResolution(intent=WorkflowIntent("calendar.block"), confidence=1)


class Message:
    def __init__(self, business_id: UUID) -> None:
        self.business_id = business_id


@pytest.mark.asyncio
async def test_on_the_pilot_every_family_text_goes_to_oma() -> None:
    families = {uuid4()}

    async def is_family(business_id: UUID) -> bool:
        return business_id in families

    intents = PilotIntents(Booking(), is_family)
    [family] = families
    said = await intents.resolve(Message(family))  # type: ignore[arg-type]
    assert said.intent == UNMATCHED_MESSAGE_INTENT
    business = await intents.resolve(Message(uuid4()))  # type: ignore[arg-type]
    assert business.intent == WorkflowIntent("calendar.block")
