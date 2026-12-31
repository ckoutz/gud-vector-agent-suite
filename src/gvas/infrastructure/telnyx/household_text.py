"""Mom Bot's reminder texts, sent from the household's own Telnyx number.

A reminder only goes to a phone that is also an authorized sender on that
number, so Mom Bot can never text anyone who couldn't already text it."""

from collections.abc import Awaitable, Callable
from uuid import UUID

from gvas.domain.identifiers import BusinessId
from gvas.domain.messages import CustomerTextRequest
from gvas.infrastructure.telnyx.customer_text import TelnyxCustomerTextAdapter
from gvas.infrastructure.telnyx.delivery import (
    TelnyxDeliveryLedger,
    TelnyxMessageSender,
    TelnyxRoutingError,
    fit_sms,
)
from gvas.infrastructure.telnyx.installations import TelnyxInstallation


class TelnyxHouseholdTexter:
    """Implements the household ``ReminderTexter`` over the Telnyx messaging API."""

    def __init__(
        self,
        sender: TelnyxMessageSender,
        installations: tuple[TelnyxInstallation, ...],
        ledger: TelnyxDeliveryLedger,
        *,
        messaging_profile_id: str | None = None,
        joined: Callable[[UUID], Awaitable[frozenset[str]]] | None = None,
    ) -> None:
        # Phones that joined the household by texting a code (when that is on).
        self._joined = joined
        self._texts = TelnyxCustomerTextAdapter(
            sender, installations, ledger, messaging_profile_id=messaging_profile_id
        )
        self._allowed: dict[BusinessId, frozenset[str]] = {}
        for installation in installations:
            self._allowed.setdefault(installation.business_id, installation.owner_numbers)

    async def send(self, business_id: UUID, phone: str, text: str, *, key: str) -> None:
        household = BusinessId(business_id)
        if phone not in self._allowed.get(household, frozenset()) and (
            self._joined is None or phone not in await self._joined(business_id)
        ):
            raise TelnyxRoutingError("that phone isn't allowed to text this household")
        await self._texts.send_text(
            CustomerTextRequest(
                business_id=household, phone_number=phone, text=fit_sms(text), idempotency_key=key
            )
        )
