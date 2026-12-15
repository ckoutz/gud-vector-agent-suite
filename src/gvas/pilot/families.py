import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.infrastructure.models import Business
from gvas.pilot.calendar import PilotEventWriter
from gvas.pilot.records import PilotFamilyRecord
from gvas.scheduling.core.messages import hash_action_token, new_action_token
from gvas.scheduling.household.calendar import HouseholdCalendar

SIGNUP_DAYS = 7
PAID, UNPAID, CANCELLED = "paid", "unpaid", "cancelled"


@dataclass(frozen=True)
class PilotInvite:
    business_id: UUID
    #: Shown once; only its hash is kept.
    code: str


@dataclass(frozen=True)
class PilotFamily:
    business_id: UUID
    name: str
    created_at: datetime
    joined_at: datetime | None
    payment_status: str | None = None


class PilotFamilies:
    """Each family is its own household, made by Cameron with a one-time code
    the family uses once to open its setup page."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    async def invite(self, name: str, *, time_zone: str = "America/Los_Angeles") -> PilotInvite:
        name = " ".join(name.split())[:80]
        if not name:
            raise ValueError("Give the family a name.")
        business_id, code, now = uuid4(), secrets.token_urlsafe(18), self._clock()
        async with self._sessions() as session, session.begin():
            session.add(
                Business(
                    id=business_id,
                    slug=f"pilot-{business_id.hex[:12]}",
                    name=name,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            session.add(
                PilotFamilyRecord(
                    business_id=business_id,
                    code_hash=hash_action_token(code),
                    code_expires_at=now + timedelta(days=SIGNUP_DAYS),
                    created_at=now,
                )
            )
        await HouseholdCalendar(self._sessions, clock=self._clock).add_member(
            business_id, name="Family", time_zone=time_zone, is_group=True, ring_rank=0
        )
        await self.open_calendars(business_id)
        return PilotInvite(business_id, code)

    async def open_calendars(self, business_id: UUID) -> None:
        """Every member's (and the Family's) own Oma calendar, so the screen
        shows the family's calendar as current from the start."""

        await PilotEventWriter(self._sessions, clock=self._clock).open(business_id)

    async def join(self, code: str) -> str | None:
        """Swaps an unused, unexpired signup code for the setup page's key, once."""

        now = self._clock()
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(PilotFamilyRecord)
                .where(PilotFamilyRecord.code_hash == hash_action_token(code))
                .with_for_update()
            )
            if row is None or row.joined_at is not None or row.code_expires_at <= now:
                return None
            key = new_action_token()
            row.setup_key_hash, row.joined_at = hash_action_token(key), now
            return key

    async def family(self, key: str) -> UUID | None:
        if not key:
            return None
        async with self._sessions() as session:
            found: UUID | None = await session.scalar(
                select(PilotFamilyRecord.business_id).where(
                    PilotFamilyRecord.setup_key_hash == hash_action_token(key)
                )
            )
        return found

    async def name(self, business_id: UUID) -> str:
        async with self._sessions() as session:
            business = await session.get(Business, business_id)
        return business.name if business else ""

    async def families(self) -> list[PilotFamily]:
        async with self._sessions() as session:
            rows = await session.execute(
                select(PilotFamilyRecord, Business.name)
                .join(Business, Business.id == PilotFamilyRecord.business_id)
                .order_by(PilotFamilyRecord.created_at)
            )
            return [
                PilotFamily(
                    row.business_id, name, row.created_at, row.joined_at, row.payment_status
                )
                for row, name in rows
            ]

    async def payment(self, business_id: UUID) -> str | None:
        async with self._sessions() as session:
            row = await session.get(PilotFamilyRecord, business_id)
        return row.payment_status if row else None

    async def record_payment(
        self,
        status: str,
        *,
        at: datetime,
        family: UUID | None = None,
        subscription: str | None = None,
        customer: str | None = None,
    ) -> bool:
        """Sets a family's status from a Stripe event, found by the family id
        (checkout) or its subscription; an event older than the last is ignored."""

        async with self._sessions() as session, session.begin():
            if family is not None:
                row = await session.get(PilotFamilyRecord, family, with_for_update=True)
            elif subscription:
                row = await session.scalar(
                    select(PilotFamilyRecord)
                    .where(PilotFamilyRecord.stripe_subscription_id == subscription)
                    .with_for_update()
                )
            else:
                row = None
            if row is None:
                return False
            if row.payment_event_at is not None and at < row.payment_event_at:
                return False
            row.payment_status, row.payment_event_at = status, at
            if subscription:
                row.stripe_subscription_id = subscription
            if customer:
                row.stripe_customer_id = customer
            return True
