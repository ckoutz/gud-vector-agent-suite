"""E-mails the nightly calendar drift counts to one address (Cameron's)."""

from datetime import date
from uuid import UUID

from gvas.domain.identifiers import BusinessId
from gvas.domain.owner_email import OwnerEmailRequest
from gvas.domain.ports import OwnerEmailPort
from gvas.scheduling.household.drift import Drift, drift_text


class EmailDriftReport:
    def __init__(self, email: OwnerEmailPort, to: str) -> None:
        self._email = email
        self._to = to

    async def report(self, day: date, drift: dict[UUID, Drift]) -> None:
        total = sum(drift.values(), Drift())
        first = min(drift)
        await self._email.send(
            OwnerEmailRequest(
                business_id=BusinessId(first),
                to=self._to,
                subject=f"Oma calendar check {day:%b %-d}: {total.mismatches} mismatches",
                text=drift_text(day, sorted(drift.items())),
                idempotency_key=f"calendar-drift:{day.isoformat()}",
            )
        )
