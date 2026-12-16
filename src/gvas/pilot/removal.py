"""Removing a pilot family's information: the whole family on Cameron's
confirmed request, and each family's texts once they are 90 days old.

Both reach pilot families only. A business without a ``pilot_families`` row
(Cameron's household, Güd Vector's businesses) is refused or skipped."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from sqlalchemy import String, cast, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.infrastructure.delivery_models import ChannelDeliveryReceipt
from gvas.infrastructure.models import Business, InboundMessage, OutboundMessage, OutboxMessage
from gvas.infrastructure.owner_command_models import OwnerCommandRecord
from gvas.infrastructure.usage_models import UsageLedgerMonth
from gvas.pilot.families import CANCELLED
from gvas.pilot.records import PilotFamilyRecord
from gvas.scheduling.household.pictures import IMAGE_NAMES
from gvas.scheduling.household.records import HouseholdNudgeRecord, HouseholdPictureRecord

#: How long a pilot family's texts and Oma's replies are kept.
MESSAGES_KEPT_FOR = timedelta(days=90)


class PictureDeleter(Protocol):
    async def delete(self, business_id: UUID, picture_id: UUID, names: Sequence[str]) -> None: ...


class FamilyRemovalError(Exception):
    """Why a family wasn't removed; nothing was deleted."""


@dataclass(frozen=True, slots=True)
class FamilyRemoved:
    name: str
    pictures: int


@dataclass(frozen=True, slots=True)
class MessagesForgotten:
    texts: int
    replies: int
    commands: int


class PilotRemoval:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    async def remove_family(
        self, business_id: UUID, *, confirm: str, pictures: PictureDeleter | None
    ) -> FamilyRemoved:
        """Delete one pilot family and everything it stored, once ``confirm``
        is the family's exact name. Its pictures go from storage first; the
        database rows go in one transaction (every family table cascades from
        the business row)."""

        async with self._sessions() as session:
            family = await session.get(PilotFamilyRecord, business_id)
            business = await session.get(Business, business_id)
            if family is None or business is None:
                raise FamilyRemovalError("That isn't a pilot family; nothing was deleted.")
            if family.stripe_subscription_id and family.payment_status != CANCELLED:
                raise FamilyRemovalError(
                    "Their Stripe subscription is still on: cancel it in Stripe first, so they "
                    "aren't charged after their information is gone. Nothing was deleted."
                )
            if " ".join(confirm.split()) != business.name:
                raise FamilyRemovalError(
                    f'To confirm, type the family\'s name exactly: "{business.name}". '
                    "Nothing was deleted."
                )
            stored = list(
                await session.scalars(
                    select(HouseholdPictureRecord.id).where(
                        HouseholdPictureRecord.business_id == business_id,
                        HouseholdPictureRecord.has_image.is_(True),
                    )
                )
            )
        if stored and pictures is None:
            raise FamilyRemovalError(
                "Picture storage isn't set up here, so their pictures can't be deleted. "
                "Nothing was deleted."
            )
        for picture in stored:
            assert pictures is not None
            await pictures.delete(business_id, picture, IMAGE_NAMES)
        async with self._sessions() as session, session.begin():
            row = await session.get(PilotFamilyRecord, business_id, with_for_update=True)
            if row is None:
                raise FamilyRemovalError("That isn't a pilot family; nothing was deleted.")
            await session.execute(
                delete(UsageLedgerMonth).where(UsageLedgerMonth.business_id == business_id)
            )
            # Delivery receipts have no business column; their keys start "<family id>:".
            await session.execute(
                delete(ChannelDeliveryReceipt).where(
                    ChannelDeliveryReceipt.delivery_key.startswith(f"{business_id}:")
                )
            )
            await session.execute(delete(Business).where(Business.id == business_id))
        return FamilyRemoved(name=business.name, pictures=len(stored))

    async def forget_old_messages(self) -> MessagesForgotten:
        """Delete pilot families' texts, Oma's replies and confirmations
        older than ``MESSAGES_KEPT_FOR``. Other businesses are never read."""

        cutoff = self._clock() - MESSAGES_KEPT_FOR
        pilot = select(PilotFamilyRecord.business_id)
        async with self._sessions() as session, session.begin():
            # Replies, the outbox and workflow runs of each text cascade with it.
            texts = await session.execute(
                delete(InboundMessage).where(
                    InboundMessage.business_id.in_(pilot), InboundMessage.received_at < cutoff
                )
            )
            replies = await session.execute(
                delete(OutboundMessage).where(
                    OutboundMessage.business_id.in_(pilot),
                    OutboundMessage.inbound_message_id.is_(None),
                    or_(
                        OutboundMessage.delivered_at < cutoff,
                        exists().where(
                            OutboxMessage.outbound_message_id == OutboundMessage.id,
                            OutboxMessage.available_at < cutoff,
                        ),
                    ),
                )
            )
            # The outbox keeps message ids without a foreign key; its old jobs go too.
            await session.execute(
                delete(OutboxMessage).where(
                    OutboxMessage.business_id.in_(pilot), OutboxMessage.available_at < cutoff
                )
            )
            commands = await session.execute(
                delete(OwnerCommandRecord).where(
                    OwnerCommandRecord.business_id.in_(pilot),
                    OwnerCommandRecord.created_at < cutoff,
                )
            )
            await session.execute(
                delete(ChannelDeliveryReceipt).where(
                    ChannelDeliveryReceipt.occurred_at < cutoff,
                    exists().where(
                        ChannelDeliveryReceipt.delivery_key.startswith(
                            cast(PilotFamilyRecord.business_id, String) + ":"
                        )
                    ),
                )
            )
            await session.execute(
                delete(HouseholdNudgeRecord).where(
                    HouseholdNudgeRecord.business_id.in_(pilot),
                    HouseholdNudgeRecord.sent_at < cutoff,
                )
            )
        return MessagesForgotten(
            texts=texts.rowcount or 0,  # type: ignore[attr-defined]
            replies=replies.rowcount or 0,  # type: ignore[attr-defined]
            commands=commands.rowcount or 0,  # type: ignore[attr-defined]
        )
