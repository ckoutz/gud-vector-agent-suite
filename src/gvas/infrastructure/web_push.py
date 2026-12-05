"""Web Push (RFC 8030/8291/8292) for the Oma Approve Home Screen app: the
payload is encrypted to the phone's keys and signed with the server's VAPID
key, so the push service can neither read nor forge it."""

import base64
import json
import logging
import os
import time
from urllib.parse import urlsplit

import http_ece  # type: ignore[import-untyped]
import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid02, b64urlencode  # type: ignore[import-untyped]

from gvas.scheduling.household.approvals import PushSubscription

logger = logging.getLogger(__name__)


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def new_vapid_key() -> tuple[str, str]:
    """A fresh (private, public) VAPID key pair, both base64url."""

    vapid = Vapid02()
    vapid.generate_keys()
    return b64urlencode(vapid.private_key.private_numbers().private_value.to_bytes(32, "big")), (
        public_key(vapid)
    )


def public_key(vapid: Vapid02) -> str:
    raw = vapid.public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return str(b64urlencode(raw))


class WebPusher:
    """Implements ``ApprovalPusher``."""

    def __init__(self, client: httpx.AsyncClient, private_key: str, subject: str) -> None:
        self._client = client
        self._vapid = Vapid02.from_raw(private_key.encode())
        self._subject = subject
        self.public_key = public_key(self._vapid)

    async def push(self, subscription: PushSubscription, payload: dict[str, str]) -> bool | None:
        sender = ec.generate_private_key(ec.SECP256R1())
        try:
            body = http_ece.encrypt(
                json.dumps(payload).encode(),
                salt=os.urandom(16),
                private_key=sender,
                dh=_unb64(subscription.p256dh),
                auth_secret=_unb64(subscription.auth),
                version="aes128gcm",
            )
        except (ValueError, TypeError, http_ece.ECEException):
            logger.warning("approval push skipped: the phone's keys are unusable")
            return False
        parts = urlsplit(subscription.endpoint)
        headers = self._vapid.sign(
            {
                "aud": f"{parts.scheme}://{parts.netloc}",
                "sub": self._subject,
                "exp": int(time.time()) + 12 * 3600,
            }
        )
        headers.update(
            {"Content-Encoding": "aes128gcm", "TTL": "300", "Urgency": "high",
             "Content-Type": "application/octet-stream"}
        )  # fmt: skip
        try:
            response = await self._client.post(
                subscription.endpoint, content=body, headers=headers, timeout=10.0
            )
        except httpx.HTTPError as error:
            logger.warning("approval push failed: %s", type(error).__name__)
            return None
        if response.status_code in {404, 410}:
            return False
        if response.status_code >= 400:
            logger.warning("approval push refused: HTTP %d", response.status_code)
            return None
        return True
