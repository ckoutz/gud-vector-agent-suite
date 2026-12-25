"""A member joins Oma by texting a one-time code (made-up people and numbers)."""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import HouseholdAwareAnswering
from gvas.domain.identifiers import BusinessId
from gvas.domain.messages import ConversationRef
from gvas.infrastructure.models import Conversation, InboundMessage, OwnerChannelEndpoint
from gvas.infrastructure.telnyx.ingress import TelnyxIngressResult, TelnyxMessagingIngress
from gvas.infrastructure.telnyx.signature import SIGNATURE_HEADER, TIMESTAMP_HEADER
from gvas.scheduling.household.approvals import HouseholdApprovals
from gvas.scheduling.household.joins import (
    JOIN_TTL,
    HouseholdJoins,
    add_request,
    intro,
    is_code_reply,
)
from gvas.scheduling.household.records import HouseholdTextConsentRecord
from gvas.scheduling.household.reminders import JOINED_SOURCE, HouseholdReminders
from scheduling_fixtures import Clock
from telnyx_fixtures import build_ingress, message_payload, seed_business, signed_request
from test_household_reminders import CAM_PHONE, _household

LA = ZoneInfo("America/Los_Angeles")
SAM_PHONE = "+15550100777"
OTHER = "+15550100888"


class Says:
    def __init__(self, said: str) -> None:
        self.said = said
        self.texts: list[str] = []

    async def answer(self, business_id: BusinessId, text: str, history: Any = (), *,
                     conversation_ref: str = "") -> str:  # fmt: skip
        self.texts.append(text)
        return self.said


class Texter:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    async def send(self, business_id: UUID, phone: str, text: str, *, key: str) -> None:
        self.sent.append((phone, text, key))


def _code(reply: str) -> str:
    return reply.split(": ", 1)[1].split(".", 1)[0]


async def _threads(factory: async_sessionmaker[AsyncSession], household: UUID,
                   *phones: str) -> dict[str, str]:  # fmt: skip
    endpoint = uuid4()
    async with factory() as session, session.begin():
        session.add(OwnerChannelEndpoint(id=endpoint, business_id=household,
                                         source_namespace="telnyx", external_endpoint_id="e",
                                         routing={}))  # fmt: skip
        await session.flush()
        for phone in phones:
            session.add(Conversation(id=uuid4(), business_id=household, endpoint_id=endpoint,
                                     external_conversation_id=f"+15550100000:{phone}",
                                     routing={}))  # fmt: skip
    return {
        phone: str(ConversationRef(business_id=BusinessId(household),
                                   external_conversation_id=f"+15550100000:{phone}"))
        for phone in phones
    }  # fmt: skip


async def _texted(factory: async_sessionmaker[AsyncSession], phone: str, words: str,
                  at: datetime) -> None:  # fmt: skip
    async with factory() as session, session.begin():
        thread = await session.scalar(
            select(Conversation).where(Conversation.external_conversation_id.endswith(phone))
        )
        assert thread is not None
        session.add(InboundMessage(id=uuid4(), business_id=thread.business_id,
                                   endpoint_id=thread.endpoint_id, conversation_id=thread.id,
                                   message_key=str(uuid4()), sender_external_id=phone,
                                   sender_role="owner", received_at=at,
                                   parts=[{"kind": "text", "text": words}],
                                   routing={}))  # fmt: skip


def test_add_request_is_only_add_and_a_single_name() -> None:
    assert add_request("add Emily") == "Emily"
    assert add_request(" Add emily to Oma. ") == "emily"
    assert add_request("add milk to the list") is None
    assert add_request("add Emily's birthday") is None
    assert "personal calendar" in intro("Sam") and "OpenAI" in intro("Sam")
    assert "Reply YES" in intro("Sam")
    assert is_code_reply("Code for Sam: K7QM-3XPD. They text it ... it works once. I'll tell you")
    assert not is_code_reply("Code for the alarm is in the drawer")


@pytest.mark.asyncio
async def test_a_member_joins_with_a_code_and_gets_texts_only_after_yes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 25, 8, tzinfo=LA))
    household, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.consent(household, ids["Cam"], CAM_PHONE, source="setup")
    joins, texter, oma = HouseholdJoins(factory, clock=clock), Texter(), Says("oma")
    router = HouseholdAwareAnswering(Says("gus"), oma, factory, clock=clock,
                                     approvals=HouseholdApprovals(factory, clock=clock),
                                     joins=joins, notify=texter)  # fmt: skip
    refs = await _threads(factory, household, CAM_PHONE, SAM_PHONE, OTHER)
    biz = BusinessId(household)

    assert await router.answer(biz, "add milk", conversation_ref=refs[CAM_PHONE]) == "oma"
    assert await router.answer(biz, "add Zed", conversation_ref=refs[CAM_PHONE]) == "oma"
    reply = await router.answer(biz, "add Emily", conversation_ref=refs[CAM_PHONE])
    assert reply.startswith("Code for Emily: ")
    code = _code(reply)
    # Someone who can't text Oma yet can't ask for a code.
    assert await joins.issue(household, "Cam", OTHER) == "Cam already texts Oma."
    assert not await joins.redeem(household, OTHER, "ABCD-EFGH")
    assert not await joins.redeem(household, CAM_PHONE, code)
    assert await joins.redeem(household, SAM_PHONE, code.lower())
    assert not await joins.redeem(household, OTHER, code)  # works once
    assert await joins.phones(household) == frozenset({SAM_PHONE})

    welcome = await router.answer(biz, code, conversation_ref=refs[SAM_PHONE])
    assert welcome == intro("Emily")
    assert texter.sent == [(CAM_PHONE, "Emily joined Oma.", texter.sent[0][2])]
    assert [r.member for r in await reminders.recipients(household)] == ["Cam"]
    # Before YES her texts go to Oma as hers; nothing is texted to her.
    assert await router.answer(biz, "what's on today", conversation_ref=refs[SAM_PHONE]) == "oma"
    assert await router._sender(household, refs[SAM_PHONE]) == ids["Emily"]
    assert await router.answer(biz, "YES", conversation_ref=refs[SAM_PHONE]) == (
        "Done: I'll text you reminders and the morning summary at this number."
    )
    assert sorted(r.member for r in await reminders.recipients(household)) == ["Cam", "Emily"]
    async with factory() as session:
        sources = set(await session.scalars(select(HouseholdTextConsentRecord.source)))
    assert JOINED_SOURCE in sources
    assert await router.answer(biz, "YES", conversation_ref=refs[SAM_PHONE]) == "oma"
    assert await router.answer(biz, "add Emily", conversation_ref=refs[CAM_PHONE]) == (
        "Emily already texts Oma."
    )


@pytest.mark.asyncio
async def test_a_code_expires(postgres_session_factory: async_sessionmaker[AsyncSession]) -> None:
    clock = Clock(datetime(2026, 12, 25, 8, tzinfo=LA))
    household, _ = await _household(postgres_session_factory, clock)
    joins = HouseholdJoins(postgres_session_factory, clock=clock)
    code = _code(await joins.issue(household, "Emily", CAM_PHONE) or "")
    clock.advance(JOIN_TTL + timedelta(seconds=1))
    assert not await joins.redeem(household, SAM_PHONE, code)


@pytest.mark.asyncio
async def test_ingress_lets_in_only_a_joined_phone_or_its_code(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id = BusinessId(uuid4())
    await seed_business(factory, business_id)
    plain = build_ingress(factory, business_id)

    class Joins:
        def __init__(self) -> None:
            self.joined: set[str] = set()

        async def phones(self, business: UUID) -> frozenset[str]:
            return frozenset(self.joined)

        async def redeem(self, business: UUID, phone: str, text: str) -> bool:
            if text == "K7QM-3XPD":
                self.joined.add(phone)
                return True
            return False

    joins = Joins()
    gated = TelnyxMessagingIngress(plain._ingest_service, plain._installations,
                                   public_key=plain._public_key,
                                   request_max_age=plain._request_max_age, clock=plain._clock,
                                   joins=joins)  # fmt: skip

    async def send(ingress: TelnyxMessagingIngress, text: str, n: int) -> TelnyxIngressResult:
        body, headers = signed_request(
            message_payload(
                id=f"40385f64-5717-4562-b3fc-2c963f66af{n:02d}",
                text=text,
                **{"from": {"phone_number": SAM_PHONE, "carrier": "C", "line_type": "Wireless"}},
            )
        )
        outcome = await ingress.handle(body=body, signature=headers[SIGNATURE_HEADER],
                                       timestamp=headers[TIMESTAMP_HEADER])  # fmt: skip
        return outcome.result

    assert await send(plain, "K7QM-3XPD", 1) is TelnyxIngressResult.UNAUTHORIZED_SENDER
    assert await send(gated, "hello", 2) is TelnyxIngressResult.UNAUTHORIZED_SENDER
    assert await send(gated, "K7QM-3XPD", 3) is TelnyxIngressResult.ACCEPTED
    assert await send(gated, "hello again", 4) is TelnyxIngressResult.ACCEPTED


@pytest.mark.asyncio
async def test_only_a_yes_straight_after_the_welcome_agrees_to_texts(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 25, 8, tzinfo=LA))
    household, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.consent(household, ids["Cam"], CAM_PHONE, source="setup")
    joins = HouseholdJoins(factory, clock=clock)
    router = HouseholdAwareAnswering(Says("gus"), Says("oma"), factory, clock=clock,
                                     approvals=HouseholdApprovals(factory, clock=clock),
                                     joins=joins)  # fmt: skip
    refs = await _threads(factory, household, CAM_PHONE, SAM_PHONE)
    biz = BusinessId(household)
    code = _code(await joins.issue(household, "Emily", CAM_PHONE) or "")
    assert await joins.redeem(household, SAM_PHONE, code)
    assert await router.answer(biz, code, conversation_ref=refs[SAM_PHONE]) == intro("Emily")
    clock.advance(timedelta(minutes=1))
    await _texted(factory, SAM_PHONE, "pizza on Friday?", clock())
    clock.advance(timedelta(minutes=1))
    await _texted(factory, SAM_PHONE, "YES", clock())
    # Her YES answers Oma's question about pizza, not the welcome.
    assert await router.answer(biz, "YES", conversation_ref=refs[SAM_PHONE]) == "oma"
    assert [r.member for r in await reminders.recipients(household)] == ["Cam"]


@pytest.mark.asyncio
async def test_an_allowed_phone_can_text_its_code_too(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 25, 8, tzinfo=LA))
    household, ids = await _household(factory, clock)
    await HouseholdReminders(factory, clock=clock).consent(
        household, ids["Cam"], CAM_PHONE, source="setup"
    )
    joins = HouseholdJoins(factory, clock=clock)
    router = HouseholdAwareAnswering(Says("gus"), Says("oma"), factory, clock=clock,
                                     approvals=HouseholdApprovals(factory, clock=clock),
                                     joins=joins)  # fmt: skip
    refs = await _threads(factory, household, SAM_PHONE)
    code = _code(await joins.issue(household, "Emily", CAM_PHONE) or "")
    # The ingress let this phone in without redeeming (it is on the number's list).
    assert await router.answer(BusinessId(household), code, conversation_ref=refs[SAM_PHONE]) == (
        intro("Emily")
    )


@pytest.mark.asyncio
async def test_a_yes_followed_by_another_text_still_counts_and_a_stopped_inviter_isnt_told(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 25, 8, tzinfo=LA))
    household, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.consent(household, ids["Cam"], CAM_PHONE, source="setup")
    joins, texter = HouseholdJoins(factory, clock=clock), Texter()
    router = HouseholdAwareAnswering(Says("gus"), Says("oma"), factory, clock=clock,
                                     approvals=HouseholdApprovals(factory, clock=clock),
                                     joins=joins, notify=texter)  # fmt: skip
    refs = await _threads(factory, household, SAM_PHONE)
    code = _code(await joins.issue(household, "Emily", CAM_PHONE) or "")
    await reminders.revoke_consent(household, ids["Cam"])
    assert await joins.redeem(household, SAM_PHONE, code)
    biz = BusinessId(household)
    assert await router.answer(biz, code, conversation_ref=refs[SAM_PHONE]) == intro("Emily")
    assert texter.sent == []
    clock.advance(timedelta(minutes=1))
    await _texted(factory, SAM_PHONE, "Oma, yes", clock())
    clock.advance(timedelta(seconds=5))
    await _texted(factory, SAM_PHONE, "thanks!", clock())
    assert await router.answer(biz, "YES", conversation_ref=refs[SAM_PHONE]) != "oma"
    assert [r.member for r in await reminders.recipients(household)] == ["Emily"]
