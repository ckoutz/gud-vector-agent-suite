"""The pilot's own Stripe webhook: a family's paid, unpaid or cancelled status.

Families pay on a Stripe-hosted Payment Link carrying their family id as
``client_reference_id``; card details never reach us. Events for anything
else in the account (Güd Vector's own checkouts) match no family and are
ignored."""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from gvas.infrastructure.stripe.signature import StripeWebhookVerifier
from gvas.pilot.families import CANCELLED, PAID, UNPAID, PilotFamilies

_SUBSCRIPTION_STATUS = {
    "active": PAID,
    "trialing": PAID,
    "past_due": UNPAID,
    "unpaid": UNPAID,
    "incomplete_expired": UNPAID,
    "canceled": CANCELLED,
}


class PilotPaymentPayloadError(ValueError):
    pass


def _id(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, str) and value else None


def _invoice_subscription(invoice: dict[str, Any]) -> str | None:
    found = _id(invoice.get("subscription"))
    if found:
        return found
    # Newer Stripe API versions move it under parent.subscription_details.
    parent = invoice.get("parent") or {}
    return _id((parent.get("subscription_details") or {}).get("subscription"))


class PilotPayments:
    def __init__(
        self, families: PilotFamilies, verifier: StripeWebhookVerifier, *, live: bool = False
    ) -> None:
        self._families = families
        self._verifier = verifier
        self._live = live

    async def handle(self, body: bytes, signature: str | None) -> bool:
        """True when the event changed a family's status. Raises
        ``StripeSignatureError`` for an unsigned or forged body."""

        self._verifier.verify(body, signature)
        try:
            event = json.loads(body)
            kind = str(event["type"])
            item: dict[str, Any] = event["data"]["object"]
            at = datetime.fromtimestamp(int(event["created"]), UTC)
        except (ValueError, KeyError, TypeError) as error:
            raise PilotPaymentPayloadError("not a Stripe event") from error
        # Test payments never count once payments are live, nor live ones before.
        if bool(event.get("livemode")) != self._live:
            return False
        record = self._families.record_payment
        # A delayed method (a bank debit) completes unpaid, then succeeds later.
        if kind in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
            if item.get("payment_status") not in ("paid", "no_payment_required"):
                return False
            try:
                family = UUID(str(item.get("client_reference_id")))
            except ValueError:
                return False
            return await record(
                PAID, at=at, family=family, subscription=_id(item.get("subscription")),
                customer=_id(item.get("customer")),
            )  # fmt: skip
        if kind in ("invoice.paid", "invoice.payment_failed"):
            subscription = _invoice_subscription(item)
            status = PAID if kind == "invoice.paid" else UNPAID
            return bool(subscription) and await record(status, at=at, subscription=subscription)
        if kind in ("customer.subscription.updated", "customer.subscription.deleted"):
            changed: str | None = (
                CANCELLED
                if kind == "customer.subscription.deleted"
                else _SUBSCRIPTION_STATUS.get(str(item.get("status")))
            )
            subscription = _id(item.get("id"))
            return bool(changed and subscription) and await record(
                str(changed), at=at, subscription=subscription
            )
        return False
