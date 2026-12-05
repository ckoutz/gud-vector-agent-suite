"""Approve on your own phone, for private things.

A private request (a person's own account, never the shared counter's) waits
for the member it belongs to. Their phone, paired once with a code and added
to the Home Screen as "Oma Approve", gets a push and offers three numbers;
they tap the one the requester shows, or Deny. A wrong number denies. A phone
without push can text "YES 47" (or "NO 47") from the member's own number
instead. A request lasts five minutes. The push says only what is asked,
never the private thing itself."""

import base64
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.messages import hash_action_token, new_action_token
from gvas.scheduling.household.display import IssuedLink
from gvas.scheduling.household.records import (
    HouseholdApprovalDeviceRecord,
    HouseholdApprovalRecord,
    HouseholdMemberRecord,
    HouseholdTextConsentRecord,
)

REQUEST_TTL = timedelta(minutes=5)
CODE_TTL = timedelta(minutes=30)
REQUESTS_PER_10_MINUTES = 5
_CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_MIN_KEY_LENGTH = 32
# Pushes go only to the browsers' own push services, never to an address a
# phone made up.
_PUSH_HOSTS = (
    ".push.apple.com",
    "fcm.googleapis.com",
    ".notify.windows.com",
    ".push.services.mozilla.com",
)
_TEXTED = re.compile(r"^\s*(yes|no)[\s,:]*(\d{2})\s*[.!]*\s*$", re.IGNORECASE)


class ApprovalError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PushSubscription:
    endpoint: str
    p256dh: str
    auth: str


class ApprovalPusher(Protocol):
    async def push(self, subscription: PushSubscription, payload: dict[str, str]) -> bool | None:
        """Sends one push. True when delivered, False when the subscription is
        gone for good (forget it), None for a passing failure."""
        ...


@dataclass(frozen=True, slots=True)
class Device:
    id: UUID
    business_id: UUID
    member_id: UUID
    label: str
    can_push: bool
    revoked_at: datetime | None = None
    last_seen_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Requested:
    id: UUID
    #: The number the requester shows; the phone offers it among two others.
    number: int
    expires_at: datetime
    #: Whether a push reached at least one of the member's phones.
    pushed: bool


@dataclass(frozen=True, slots=True)
class Pending:
    id: UUID
    what: str
    source: str
    choices: tuple[int, ...]
    expires_at: datetime


def _code_hash(code: str) -> str | None:
    folded = "".join(code.split()).replace("-", "").upper()
    if len(folded) != 8 or any(c not in _CODE_LETTERS for c in folded):
        return None
    return hash_action_token("approve:" + folded)


def push_endpoint_allowed(endpoint: str) -> bool:
    parts = urlsplit(endpoint)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(
        host == suffix.lstrip(".") or host.endswith(suffix) for suffix in _PUSH_HOSTS
    )


def push_keys_valid(subscription: PushSubscription) -> bool:
    """The phone's P-256 key (65-byte point) and 16-byte auth secret, base64url."""

    try:
        raw = base64.urlsafe_b64decode(subscription.p256dh + "=" * (-len(subscription.p256dh) % 4))
        auth = base64.urlsafe_b64decode(subscription.auth + "=" * (-len(subscription.auth) % 4))
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    except (ValueError, TypeError):
        return False
    return len(raw) == 65 and len(auth) == 16


class HouseholdApprovals:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        pusher: ApprovalPusher | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        numbers: Callable[[], int] = lambda: 10 + secrets.randbelow(90),
    ) -> None:
        self._sessions = sessions
        self._pusher = pusher
        self._clock = clock
        self._numbers = numbers

    @property
    def can_push(self) -> bool:
        return self._pusher is not None

    async def _person(self, session: AsyncSession, business_id: UUID, member_id: UUID) -> None:
        row = await session.get(HouseholdMemberRecord, member_id)
        if row is None or row.business_id != business_id:
            raise ApprovalError("That person isn't in this household.")
        if row.is_group or not row.does_chores:
            raise ApprovalError("Approvals go to a person, not the Family or a pet.")

    # Pairing a phone

    async def issue_code(self, business_id: UUID, member_id: UUID, label: str) -> IssuedLink:
        """A one-time code (like ``K7QM-3XPD``) that pairs this member's phone."""

        code = "".join(secrets.choice(_CODE_LETTERS) for _ in range(8))
        device_id = uuid4()
        async with self._sessions() as session, session.begin():
            await self._person(session, business_id, member_id)
            session.add(
                HouseholdApprovalDeviceRecord(
                    id=device_id, business_id=business_id, member_id=member_id,
                    label=label.strip()[:80] or "Phone", token_hash=_code_hash(code),
                    created_at=self._clock(),
                )
            )  # fmt: skip
        return IssuedLink(device_id, f"{code[:4]}-{code[4:]}")

    async def redeem(self, code: str) -> str | None:
        """Swaps a fresh, unused code for the phone's key, once."""

        hashed = _code_hash(code)
        if hashed is None:
            return None
        now = self._clock()
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(HouseholdApprovalDeviceRecord)
                .where(HouseholdApprovalDeviceRecord.token_hash == hashed)
                .with_for_update()
            )
            if (
                row is None
                or row.revoked_at is not None
                or row.last_seen_at is not None
                or now - row.created_at > CODE_TTL
            ):
                return None
            token = new_action_token()
            row.token_hash, row.last_seen_at = hash_action_token(token), now
            return token

    async def device(self, token: str) -> Device | None:
        """The live phone a key opens, or None."""

        if not _MIN_KEY_LENGTH <= len(token) <= 128:
            return None
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(HouseholdApprovalDeviceRecord).where(
                    HouseholdApprovalDeviceRecord.token_hash == hash_action_token(token)
                )
            )
            if row is None or row.revoked_at is not None:
                return None
            row.last_seen_at = self._clock()
            return _device(row)

    async def subscribe(self, device: Device, subscription: PushSubscription | None) -> None:
        """Saves (or with None, forgets) the phone's Web Push subscription."""

        if subscription is not None and not push_endpoint_allowed(subscription.endpoint):
            raise ApprovalError("That isn't a browser push address.")
        if subscription is not None and not push_keys_valid(subscription):
            raise ApprovalError("Those aren't a browser's push keys.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdApprovalDeviceRecord, device.id, with_for_update=True)
            if row is None or row.revoked_at is not None:
                raise ApprovalError("This phone was turned off.")
            row.push_endpoint = subscription.endpoint if subscription else None
            row.push_p256dh = subscription.p256dh if subscription else None
            row.push_auth = subscription.auth if subscription else None

    async def devices(self, business_id: UUID) -> list[Device]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdApprovalDeviceRecord)
                .where(HouseholdApprovalDeviceRecord.business_id == business_id)
                .order_by(HouseholdApprovalDeviceRecord.created_at)
            )
            return [_device(row) for row in rows]

    async def revoke(self, business_id: UUID, device_id: UUID) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdApprovalDeviceRecord, device_id, with_for_update=True)
            if row is None or row.business_id != business_id:
                return False
            if row.revoked_at is None:
                row.revoked_at = self._clock()
            row.push_endpoint = row.push_p256dh = row.push_auth = None
            return True

    # Requests

    async def request(
        self, business_id: UUID, member_id: UUID, what: str, *, source: str
    ) -> Requested:
        """Asks ``member_id`` to approve ``what``; pushes to their phones."""

        what = " ".join(what.split())[:120]
        if not what:
            raise ApprovalError("Say what needs approving.")
        now = self._clock()
        number = self._numbers()
        decoys: set[int] = set()
        while len(decoys) < 2:
            if (other := self._numbers()) != number:
                decoys.add(other)
        choices = sorted({number, *decoys})
        approval_id = uuid4()
        async with self._sessions() as session, session.begin():
            await self._person(session, business_id, member_id)
            recent = await session.scalar(
                select(func.count()).where(
                    HouseholdApprovalRecord.business_id == business_id,
                    HouseholdApprovalRecord.member_id == member_id,
                    HouseholdApprovalRecord.created_at > now - timedelta(minutes=10),
                )
            )
            if (recent or 0) >= REQUESTS_PER_10_MINUTES:
                raise ApprovalError("Too many approval requests; try again in a few minutes.")
            session.add(
                HouseholdApprovalRecord(
                    id=approval_id, business_id=business_id, member_id=member_id, what=what,
                    source=source[:40], number=number,
                    choices=",".join(str(c) for c in choices), created_at=now,
                    expires_at=now + REQUEST_TTL,
                )
            )  # fmt: skip
            phones = list(
                await session.scalars(
                    select(HouseholdApprovalDeviceRecord).where(
                        HouseholdApprovalDeviceRecord.business_id == business_id,
                        HouseholdApprovalDeviceRecord.member_id == member_id,
                        HouseholdApprovalDeviceRecord.revoked_at.is_(None),
                        HouseholdApprovalDeviceRecord.push_endpoint.is_not(None),
                    )
                )
            )
            targets = [
                (row.id, PushSubscription(row.push_endpoint, row.push_p256dh, row.push_auth))
                for row in phones
                if row.push_endpoint and row.push_p256dh and row.push_auth
            ]
        pushed = False
        if self._pusher is not None:
            payload = {"title": "Oma needs your OK", "body": what, "url": "/approve"}
            for device_id, subscription in targets:
                delivered = await self._pusher.push(subscription, payload)
                pushed = pushed or bool(delivered)
                if delivered is False:
                    await self._forget(device_id, subscription.endpoint)
        return Requested(approval_id, number, now + REQUEST_TTL, pushed)

    async def _forget(self, device_id: UUID, endpoint: str) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdApprovalDeviceRecord, device_id, with_for_update=True)
            if row is not None and row.push_endpoint == endpoint:
                row.push_endpoint = row.push_p256dh = row.push_auth = None

    async def pending(self, device: Device) -> list[Pending]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdApprovalRecord)
                .where(
                    HouseholdApprovalRecord.business_id == device.business_id,
                    HouseholdApprovalRecord.member_id == device.member_id,
                    HouseholdApprovalRecord.decided_at.is_(None),
                    HouseholdApprovalRecord.expires_at > self._clock(),
                )
                .order_by(HouseholdApprovalRecord.created_at.desc())
            )
            return [
                Pending(
                    row.id,
                    row.what,
                    row.source,
                    tuple(int(c) for c in row.choices.split(",")),
                    row.expires_at,
                )  # fmt: skip
                for row in rows
            ]

    async def decide(self, device: Device, approval_id: UUID, pick: int | None) -> str:
        """The phone's answer: the matching number approves; Deny or any other
        number denies. Returns the outcome."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdApprovalRecord, approval_id, with_for_update=True)
            if (
                row is None
                or row.business_id != device.business_id
                or row.member_id != device.member_id
            ):
                raise ApprovalError("No such request.")
            return self._settle(row, pick, device.label)

    async def decide_by_text(self, business_id: UUID, phone: str, text: str) -> str | None:
        """A texted "YES 47" / "NO 47" from the member's own phone; None when
        the text isn't one or no request of theirs is waiting."""

        said = _TEXTED.match(text)
        if said is None or not phone:
            return None
        number = int(said.group(2))
        async with self._sessions() as session, session.begin():
            member_id = await session.scalar(
                select(HouseholdTextConsentRecord.member_id).where(
                    HouseholdTextConsentRecord.business_id == business_id,
                    HouseholdTextConsentRecord.phone == phone,
                    HouseholdTextConsentRecord.revoked_at.is_(None),
                )
            )
            if member_id is None:
                return None
            waiting = list(
                await session.scalars(
                    select(HouseholdApprovalRecord)
                    .where(
                        HouseholdApprovalRecord.business_id == business_id,
                        HouseholdApprovalRecord.member_id == member_id,
                        HouseholdApprovalRecord.decided_at.is_(None),
                        HouseholdApprovalRecord.expires_at > self._clock(),
                    )
                    .order_by(HouseholdApprovalRecord.created_at.desc())
                    .with_for_update()
                )
            )
            if not waiting:
                return None
            yes = said.group(1).lower() == "yes"
            # The number picks the request; a wrong one denies only when a
            # single request is waiting, so it can't settle another one.
            row = next((r for r in waiting if r.number == number), None)
            if row is None:
                if len(waiting) > 1:
                    return "No waiting request has that number; nothing was approved."
                row = waiting[0]
            outcome = self._settle(row, number if yes else None, "text")
            if outcome == "approved":
                return f"Approved: {row.what}."
            if yes:
                return "That number didn't match, so it was denied."
            return f"Denied: {row.what}."

    def _settle(self, row: HouseholdApprovalRecord, pick: int | None, by: str) -> str:
        now = self._clock()
        if row.decided_at is not None and row.outcome:
            return row.outcome
        if row.expires_at <= now:
            return "expired"
        row.outcome = "approved" if pick is not None and pick == row.number else "denied"
        row.decided_at, row.decided_by = now, by[:80]
        return row.outcome

    async def outcome(self, business_id: UUID, approval_id: UUID) -> str | None:
        """ "pending", "approved", "denied" or "expired"; None for no such request."""

        async with self._sessions() as session:
            row = await session.get(HouseholdApprovalRecord, approval_id)
        if row is None or row.business_id != business_id:
            return None
        if row.outcome:
            return row.outcome
        return "expired" if row.expires_at <= self._clock() else "pending"

    async def member_by_phone(self, business_id: UUID, phone: str) -> UUID | None:
        """The member who agreed to texts at ``phone``: who a text speaks for."""

        async with self._sessions() as session:
            member: UUID | None = await session.scalar(
                select(HouseholdTextConsentRecord.member_id).where(
                    HouseholdTextConsentRecord.business_id == business_id,
                    HouseholdTextConsentRecord.phone == phone,
                    HouseholdTextConsentRecord.revoked_at.is_(None),
                )
            )
        return member


def _device(row: HouseholdApprovalDeviceRecord) -> Device:
    return Device(
        row.id, row.business_id, row.member_id, row.label, row.push_endpoint is not None,
        row.revoked_at, row.last_seen_at,
    )  # fmt: skip
