"""Removing pilot families' information: one family on a confirmed request,
and pilot texts after 90 days. Neither ever reaches another family or
Cameron's household, whose texts are kept exactly as before."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.infrastructure.delivery_models import ChannelDeliveryReceipt
from gvas.infrastructure.models import (
    Conversation,
    InboundMessage,
    OutboundMessage,
    OutboxMessage,
    OwnerChannelEndpoint,
)
from gvas.infrastructure.owner_command_models import OwnerCommandRecord
from gvas.infrastructure.usage_models import UsageLedgerMonth
from gvas.pilot.families import PilotFamilies
from gvas.pilot.records import PilotFamilyRecord
from gvas.pilot.removal import FamilyRemovalError, PilotRemoval
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.groceries import HouseholdGroceries
from gvas.scheduling.household.records import HouseholdPictureRecord
from scheduling_fixtures import Clock, seed_business

ZONE = "America/Los_Angeles"
NOW = datetime(2026, 12, 16, 12, tzinfo=ZoneInfo(ZONE))
AGES = {"day 10": 10, "day 89": 89, "day 91": 91, "day 400": 400}


class FakePictures:
    def __init__(self) -> None:
        self.deleted: list[tuple[UUID, UUID]] = []

    async def delete(self, business_id: UUID, picture_id: UUID, names: Sequence[str]) -> None:
        self.deleted.append((business_id, picture_id))


def words(said: str) -> list[dict[str, str]]:
    return [{"kind": "text", "text": said}]


async def fill(factory: async_sessionmaker[AsyncSession], business: UUID) -> None:
    """Texts and replies of each age in ``AGES``, an Oma-started text, a
    confirmation, a picture, a shopping line, a member and usage counts."""

    clock = Clock(NOW)
    await HouseholdCalendar(factory, clock=clock).add_member(business, name="Kid", time_zone=ZONE)
    await HouseholdGroceries(factory, clock=clock).add(business, ["milk"], by="x")
    endpoint, conversation = uuid4(), uuid4()
    async with factory() as session, session.begin():
        session.add(OwnerChannelEndpoint(id=endpoint, business_id=business,
                                         source_namespace="test",
                                         external_endpoint_id=str(business),
                                         routing={}))  # fmt: skip
        await session.flush()
        session.add(Conversation(id=conversation, business_id=business, endpoint_id=endpoint,
                                 external_conversation_id="chat", routing={}))  # fmt: skip
        await session.flush()
        for label, days in AGES.items():
            inbound = uuid4()
            session.add(InboundMessage(id=inbound, business_id=business, endpoint_id=endpoint,
                                       conversation_id=conversation, message_key=label,
                                       sender_external_id="someone", sender_role="owner",
                                       received_at=NOW - timedelta(days=days), parts=words(label),
                                       routing={}))  # fmt: skip
            await session.flush()
            reply = uuid4()
            session.add(OutboundMessage(id=reply, business_id=business,
                                        conversation_id=conversation, inbound_message_id=inbound,
                                        parts=words(f"re {label}"), status="delivered",
                                        correlation_id=f"{business}-{label}",
                                        delivered_at=NOW - timedelta(days=days)))  # fmt: skip
            await session.flush()
            session.add(OutboxMessage(business_id=business, outbound_message_id=reply,
                                      inbound_message_id=inbound, command_type="send",
                                      payload={}, status="done",
                                      available_at=NOW - timedelta(days=days)))  # fmt: skip
            session.add(OwnerCommandRecord(id=uuid4(), business_id=business,
                                           conversation_ref="chat", tool="t", arguments={},
                                           summary=label, sensitive=False, requested_text=label,
                                           state="applied", created_at=NOW - timedelta(days=days),
                                           expires_at=NOW - timedelta(days=days)))  # fmt: skip
            session.add(ChannelDeliveryReceipt(delivery_key=f"{business}:chat:{label}",
                                               status="delivered",
                                               occurred_at=NOW - timedelta(days=days)))  # fmt: skip
        # Oma's own morning text, 100 days ago, with no text it answers.
        started = uuid4()
        session.add(OutboundMessage(id=started, business_id=business,
                                    conversation_id=conversation, parts=words("good morning"),
                                    status="delivered", correlation_id=f"{business}-morning",
                                    delivered_at=NOW - timedelta(days=100)))  # fmt: skip
        session.add(HouseholdPictureRecord(id=uuid4(), business_id=business, state="board",
                                           media_type="image/jpeg", has_image=True,
                                           created_at=NOW))  # fmt: skip
        session.add(UsageLedgerMonth(business_id=business, kind="messages",
                                     month=NOW.date().replace(day=1), units=3,
                                     updated_at=NOW))  # fmt: skip


async def rows(factory: async_sessionmaker[AsyncSession], business: UUID) -> dict[str, int]:
    """Every table's row count for ``business`` (each table with a business_id)."""

    async with factory() as session:
        tables = (
            await session.execute(
                text(
                    "select table_name from information_schema.columns "
                    "where table_schema = current_schema() and column_name = 'business_id'"
                )
            )
        ).scalars()
        counts = {}
        for table in sorted(tables):
            counts[table] = (
                await session.execute(
                    text(f'select count(*) from "{table}" where business_id = :b'),  # noqa: S608
                    {"b": business},
                )
            ).scalar_one()
        counts["businesses"] = (
            await session.execute(
                text("select count(*) from businesses where id = :b"), {"b": business}
            )
        ).scalar_one()
    return {table: n for table, n in counts.items() if n}


async def receipts(factory: async_sessionmaker[AsyncSession], business: UUID) -> list[str]:
    async with factory() as session:
        found = await session.execute(
            text("select delivery_key from channel_delivery_receipts where delivery_key like :k"),
            {"k": f"{business}:%"},
        )
        return sorted(key.rsplit(":", 1)[1] for key in found.scalars())


async def said(factory: async_sessionmaker[AsyncSession], business: UUID) -> list[str]:
    async with factory() as session:
        found = await session.execute(
            text("select message_key from inbound_messages where business_id = :b"), {"b": business}
        )
        return sorted(found.scalars())


async def three(factory: async_sessionmaker[AsyncSession]) -> tuple[UUID, UUID, UUID]:
    families = PilotFamilies(factory, clock=Clock(NOW))
    alpha = (await families.invite("Alpha family")).business_id
    bravo = (await families.invite("Bravo family")).business_id
    home = await seed_business(factory, "home")
    for business in (alpha, bravo, home):
        await fill(factory, business)
    return alpha, bravo, home


@pytest.mark.asyncio
async def test_pilot_texts_go_after_90_days_and_the_household_keeps_every_text(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    alpha, bravo, home = await three(factory)
    before = await rows(factory, home)

    forgotten = await PilotRemoval(factory, clock=Clock(NOW)).forget_old_messages()

    assert (forgotten.texts, forgotten.commands) == (4, 4)  # 2 per pilot family
    assert forgotten.replies == 2  # each family's Oma-started text
    for family in (alpha, bravo):
        assert await said(factory, family) == ["day 10", "day 89"]
        assert await receipts(factory, family) == ["day 10", "day 89"]
        kept = await rows(factory, family)
        assert kept["inbound_messages"] == 2 and kept["outbound_messages"] == 2
        assert kept["outbox_messages"] == 2 and kept["owner_commands"] == 2
        assert kept["household_pictures"] == 1 and kept["household_grocery_items"] == 1
    assert await said(factory, home) == sorted(AGES)
    assert await receipts(factory, home) == sorted(AGES)
    assert await rows(factory, home) == before

    # A second sweep finds nothing more.
    again = await PilotRemoval(factory, clock=Clock(NOW)).forget_old_messages()
    assert (again.texts, again.replies, again.commands) == (0, 0, 0)


@pytest.mark.asyncio
async def test_removing_a_family_deletes_only_that_family_after_its_name_is_typed(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    alpha, bravo, home = await three(factory)
    bravo_before, home_before = await rows(factory, bravo), await rows(factory, home)
    removal, pictures = PilotRemoval(factory, clock=Clock(NOW)), FakePictures()

    for business, confirm in ((alpha, "alpha family"), (alpha, ""), (home, "home"),
                              (uuid4(), "Alpha family")):  # fmt: skip
        with pytest.raises(FamilyRemovalError, match="Nothing was deleted|nothing was deleted"):
            await removal.remove_family(business, confirm=confirm, pictures=pictures)
    with pytest.raises(FamilyRemovalError, match="Picture storage"):
        await removal.remove_family(alpha, confirm="Alpha family", pictures=None)
    assert pictures.deleted == []
    async with factory() as session, session.begin():
        paying = await session.get(PilotFamilyRecord, alpha)
        assert paying is not None
        paying.stripe_subscription_id, paying.payment_status = "sub_test", "paid"
    with pytest.raises(FamilyRemovalError, match="cancel it in Stripe first"):
        await removal.remove_family(alpha, confirm="Alpha family", pictures=pictures)
    async with factory() as session, session.begin():
        paying = await session.get(PilotFamilyRecord, alpha)
        assert paying is not None
        paying.payment_status = "cancelled"
    assert (await rows(factory, alpha))["inbound_messages"] == len(AGES)

    removed = await removal.remove_family(alpha, confirm=" Alpha  family ", pictures=pictures)

    assert (removed.name, removed.pictures) == ("Alpha family", 1)
    assert [business for business, _ in pictures.deleted] == [alpha]
    assert await rows(factory, alpha) == {}
    assert await receipts(factory, alpha) == []
    assert await receipts(factory, bravo) == sorted(AGES)
    assert await rows(factory, bravo) == bravo_before
    assert await rows(factory, home) == home_before
    with pytest.raises(FamilyRemovalError, match="isn't a pilot family"):
        await removal.remove_family(alpha, confirm="Alpha family", pictures=pictures)


def test_every_family_table_is_deleted_with_the_family() -> None:
    from gvas.infrastructure.models import Base

    dangling: list[Any] = []
    for table in Base.metadata.sorted_tables:
        column = table.columns.get("business_id")
        if column is None or table.name == "usage_ledger_months":
            continue
        # Straight to businesses, or through a parent row that cascades from it.
        if not any(k.ondelete == "CASCADE" for k in column.foreign_keys):
            dangling.append(table.name)
    assert dangling == []
