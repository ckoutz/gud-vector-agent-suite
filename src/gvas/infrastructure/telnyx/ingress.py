import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import UUID

import httpx

from gvas.application.ingestion import IngestionStatus, IngestOwnerMessageService
from gvas.domain.identifiers import MessageId
from gvas.infrastructure.telnyx.events import (
    TelnyxInboundMessageEvent,
    TelnyxPayloadError,
    inbound_message_of,
    parse_webhook,
)
from gvas.infrastructure.telnyx.installations import TelnyxInstallationDirectory
from gvas.infrastructure.telnyx.normalization import TelnyxNormalizationError, normalize_event
from gvas.infrastructure.telnyx.signature import verify_signature


class TelnyxIngressResult(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    IGNORED = "ignored"
    UNKNOWN_INSTALLATION = "unknown_installation"
    UNAUTHORIZED_SENDER = "unauthorized_sender"


@dataclass(frozen=True)
class TelnyxIngressOutcome:
    result: TelnyxIngressResult
    message_id: MessageId | None = None
    detail: str | None = None


def _utc_now() -> datetime:
    return datetime.now(tz=UTC)


PICTURES_PER_TEXT = 3
PICTURE_BYTES = 5_000_000
PICTURE_PREFIX = "[picture:"


class PictureSink(Protocol):
    async def intake(self, business_id: UUID, images: Sequence[tuple[bytes, str]]) -> list[UUID]:
        """Keeps the pictures; returns their ids."""
        ...


class JoinedPhones(Protocol):
    async def phones(self, business_id: UUID) -> frozenset[str]: ...

    async def redeem(self, business_id: UUID, phone: str, text: str) -> bool: ...


class TelnyxMessagingIngress:
    """Verifies Telnyx webhooks and performs only the durable ingress handoff.

    Every outcome other than a failed signature or a malformed body is
    acknowledged, so Telnyx stops redelivering: status events for our own
    messages, texts from numbers that are not the configured owner, and
    messages with no text are all dropped silently. Unknown senders are never
    replied to.
    """

    def __init__(
        self,
        ingest_service: IngestOwnerMessageService,
        installations: TelnyxInstallationDirectory,
        *,
        public_key: str,
        request_max_age: timedelta,
        clock: Callable[[], datetime] = _utc_now,
        pictures: PictureSink | None = None,
        picture_businesses: frozenset[str] = frozenset(),
        media_client: httpx.AsyncClient | None = None,
        joins: JoinedPhones | None = None,
    ) -> None:
        self._joins = joins
        self._pictures = pictures
        self._picture_businesses = picture_businesses
        self._media_client = media_client
        self._ingest_service = ingest_service
        self._installations = installations
        self._public_key = public_key
        self._request_max_age = request_max_age
        self._clock = clock

    async def handle(
        self, *, body: bytes, signature: str | None, timestamp: str | None
    ) -> TelnyxIngressOutcome:
        verify_signature(
            public_key=self._public_key,
            body=body,
            signature=signature,
            timestamp=timestamp,
            now=self._clock(),
            max_age=self._request_max_age,
        )
        webhook = parse_webhook(_decode(body))
        event = inbound_message_of(webhook)
        if event is None:
            return TelnyxIngressOutcome(TelnyxIngressResult.IGNORED, detail=webhook.data.event_type)
        return await self._ingest(event)

    async def _ingest(self, event: TelnyxInboundMessageEvent) -> TelnyxIngressOutcome:
        message = event.message
        installation = await self._installations.find(message.business_number)
        if installation is None:
            return TelnyxIngressOutcome(
                TelnyxIngressResult.UNKNOWN_INSTALLATION, detail="unknown telnyx number"
            )
        if not installation.is_authorized_owner(message.sender_number):
            if not await self._joined(
                installation.business_id, message.sender_number, message.text
            ):
                return TelnyxIngressOutcome(
                    TelnyxIngressResult.UNAUTHORIZED_SENDER,
                    detail="sender is not an authorized owner",
                )
            installation = installation.model_copy(
                update={"owner_numbers": installation.owner_numbers | {message.sender_number}}
            )
        if str(installation.business_id) in self._picture_businesses:
            event = await self._with_pictures(event, UUID(str(installation.business_id)))
        try:
            inbound = normalize_event(event, installation)
        except TelnyxNormalizationError as error:
            return TelnyxIngressOutcome(TelnyxIngressResult.IGNORED, detail=str(error))
        outcome = await self._ingest_service.ingest(inbound)
        if outcome.status is IngestionStatus.DUPLICATE:
            return TelnyxIngressOutcome(TelnyxIngressResult.DUPLICATE)
        return TelnyxIngressOutcome(TelnyxIngressResult.ACCEPTED, message_id=outcome.message_id)

    async def _joined(self, business_id: UUID, sender: str, text: str | None) -> bool:
        """A phone that joined the household, or is texting its join code now."""

        if self._joins is None:
            return False
        household = UUID(str(business_id))
        return sender in await self._joins.phones(household) or await self._joins.redeem(
            household, sender, text or ""
        )

    async def _with_pictures(
        self, event: TelnyxInboundMessageEvent, business_id: UUID
    ) -> TelnyxInboundMessageEvent:
        """Saves a household text's pictures right away (the carrier's links
        expire) and tells Mom Bot about them in the text. Links are never
        logged or kept."""

        message = event.message
        if self._pictures is None or self._media_client is None or not message.media:
            return event
        images: list[tuple[bytes, str]] = []
        for media in message.media:
            kind = (media.content_type or "").split(";")[0].strip().lower()
            if not media.url or not kind.startswith("image/"):
                continue
            if len(images) >= PICTURES_PER_TEXT:
                break
            try:
                response = await self._media_client.get(media.url, timeout=20.0)
            except httpx.HTTPError:
                continue
            if response.status_code == 200 and 0 < len(response.content) <= PICTURE_BYTES:
                images.append((response.content, kind))
        if not images:
            return event
        ids = await self._pictures.intake(business_id, images)
        if not ids:
            return event
        caption = (message.text or "").strip()
        text = f"{PICTURE_PREFIX}{','.join(str(i) for i in ids)}] {caption}".strip()
        return event.model_copy(update={"message": message.model_copy(update={"text": text})})


def _decode(body: bytes) -> Mapping[str, object]:
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise TelnyxPayloadError("request body is not valid JSON") from error
    if not isinstance(payload, dict):
        raise TelnyxPayloadError("request body is not a JSON object")
    return payload
