import base64
import json
from datetime import datetime, timedelta
from itertools import cycle
from uuid import uuid4
from zoneinfo import ZoneInfo

import http_ece  # type: ignore[import-untyped]
import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.infrastructure.web_push import WebPusher, new_vapid_key
from gvas.interfaces.http.household import create_household_approval_router
from gvas.scheduling.household.approvals import (
    ApprovalError,
    HouseholdApprovals,
    PushSubscription,
    push_endpoint_allowed,
)
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import Clock
from test_household_reminders import CAM_PHONE, _household

LA = ZoneInfo("America/Los_Angeles")
APPLE = "https://web.push.apple.com/QAbc"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


P256DH = _b64(
    ec.generate_private_key(ec.SECP256R1())
    .public_key()
    .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
)
AUTH = _b64(b"0123456789abcdef")


class Pusher:
    def __init__(self, result: bool | None = True) -> None:
        self.result = result
        self.sent: list[tuple[str, dict[str, str]]] = []

    async def push(self, subscription: PushSubscription, payload: dict[str, str]) -> bool | None:
        self.sent.append((subscription.endpoint, payload))
        return self.result


@pytest.mark.asyncio
async def test_phone_approves_only_with_the_matching_number(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 5, 20, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    pusher = Pusher()
    approvals = HouseholdApprovals(
        factory, pusher=pusher, clock=clock, numbers=cycle([47, 47, 12, 83, 30, 61, 18]).__next__
    )
    code = await approvals.issue_code(business_id, ids["Cam"], "Cam's iPhone")
    token = await approvals.redeem(code.token.lower())
    assert token and await approvals.redeem(code.token) is None  # works once
    phone = await approvals.device(token)
    assert phone is not None and phone.member_id == ids["Cam"]
    with pytest.raises(ApprovalError):
        await approvals.subscribe(phone, PushSubscription("https://evil.example/x", "k", "a"))
    with pytest.raises(ApprovalError, match="keys"):
        await approvals.subscribe(phone, PushSubscription(APPLE, "k", "a"))
    await approvals.subscribe(phone, PushSubscription(APPLE, P256DH, AUTH))

    asked = await approvals.request(business_id, ids["Cam"], "Read Cam's bills", source="text")
    assert asked.number == 47 and asked.pushed
    [(endpoint, payload)] = pusher.sent
    assert endpoint == APPLE and payload["body"] == "Read Cam's bills"
    phone = await approvals.device(token)
    assert phone is not None
    [waiting] = await approvals.pending(phone)
    assert waiting.choices == (12, 47, 83)
    assert await approvals.decide(phone, asked.id, 12) == "denied"
    assert await approvals.decide(phone, asked.id, 47) == "denied"  # already settled
    again = await approvals.request(business_id, ids["Cam"], "Read Cam's bills", source="text")
    assert await approvals.decide(phone, again.id, again.number) == "approved"
    assert await approvals.outcome(business_id, again.id) == "approved"

    # Emily's request never shows on Cam's phone, and Cam's phone can't answer it.
    hers = await approvals.request(business_id, ids["Emily"], "Read Emily's mail", source="text")
    assert await approvals.pending(phone) == []
    with pytest.raises(ApprovalError):
        await approvals.decide(phone, hers.id, hers.number)
    late = await approvals.request(business_id, ids["Cam"], "Late", source="text")
    clock.advance(timedelta(minutes=6))
    assert await approvals.decide(phone, late.id, late.number) == "expired"
    with pytest.raises(ApprovalError, match="pet"):
        await HouseholdReminders(factory, clock=clock).set_does_chores(
            business_id, ids["Murphy"], on=False
        )
        await approvals.request(business_id, ids["Murphy"], "Treat", source="text")
    pusher.result = False  # the phone uninstalled the app
    await approvals.request(business_id, ids["Cam"], "Again", source="text")
    [device] = await approvals.devices(business_id)
    assert not device.can_push
    assert await approvals.revoke(business_id, device.id)
    assert await approvals.device(token) is None


@pytest.mark.asyncio
async def test_texted_yes_and_number_from_the_members_own_phone(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 5, 20, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    await HouseholdReminders(factory, clock=clock).consent(
        business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron"
    )
    approvals = HouseholdApprovals(factory, clock=clock)
    asked = await approvals.request(business_id, ids["Cam"], "Test", source="text")
    assert not asked.pushed
    wrong = 10 if asked.number != 10 else 11
    assert (
        await approvals.decide_by_text(business_id, "+15550000000", f"YES {asked.number}") is None
    )
    assert await approvals.decide_by_text(business_id, CAM_PHONE, "YES") is None
    said = await approvals.decide_by_text(business_id, CAM_PHONE, f"yes {wrong}")
    assert said == "That number didn't match, so it was denied."
    assert await approvals.decide_by_text(business_id, CAM_PHONE, f"YES {asked.number}") is None
    again = await approvals.request(business_id, ids["Cam"], "Test", source="text")
    said = await approvals.decide_by_text(business_id, CAM_PHONE, f"YES {again.number}.")
    assert said == "Approved: Test."
    first = await approvals.request(business_id, ids["Cam"], "First", source="text")
    second = await approvals.request(business_id, ids["Cam"], "Second", source="text")
    others = {first.number, second.number}
    stray = next(n for n in range(10, 100) if n not in others)
    said = await approvals.decide_by_text(business_id, CAM_PHONE, f"YES {stray}")
    assert said == "No waiting request has that number; nothing was approved."
    if first.number != second.number:
        said = await approvals.decide_by_text(business_id, CAM_PHONE, f"NO {first.number}")
        assert said == "Denied: First."
        assert await approvals.outcome(business_id, second.id) == "pending"
    assert await approvals.member_by_phone(business_id, CAM_PHONE) == ids["Cam"]


@pytest.mark.asyncio
async def test_push_is_encrypted_to_the_phone_and_signed() -> None:
    receiver = ec.generate_private_key(ec.SECP256R1())
    raw = receiver.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    auth = b"0123456789abcdef"
    b64 = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=").decode()  # noqa: E731
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201 if len(seen) == 1 else 410)

    private, public = new_vapid_key()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pusher = WebPusher(client, private, "mailto:test@example.com")
        subscription = PushSubscription(APPLE, b64(raw), b64(auth))
        assert await pusher.push(subscription, {"title": "Oma needs your OK", "body": "Test"})
        assert await pusher.push(subscription, {"title": "x", "body": "y"}) is False
        broken = PushSubscription(APPLE, "k", "a")
        assert await pusher.push(broken, {"title": "x", "body": "y"}) is False
        assert len(seen) == 2
    request = seen[0]
    assert request.headers["Content-Encoding"] == "aes128gcm"
    assert request.headers["Authorization"].startswith("vapid t=")
    assert f"k={public}" in request.headers["Authorization"]
    body = http_ece.decrypt(  # type: ignore[no-untyped-call]
        request.content, private_key=receiver, auth_secret=auth,
                            version="aes128gcm")  # fmt: skip
    assert json.loads(body) == {"title": "Oma needs your OK", "body": "Test"}


def test_pushes_go_only_to_browser_push_services() -> None:
    assert push_endpoint_allowed("https://web.push.apple.com/abc")
    assert push_endpoint_allowed("https://fcm.googleapis.com/fcm/send/abc")
    assert not push_endpoint_allowed("http://web.push.apple.com/abc")
    assert not push_endpoint_allowed("https://push.apple.com.evil.example/abc")
    assert not push_endpoint_allowed("https://169.254.169.254/latest")


@pytest.mark.asyncio
async def test_approval_routes_answer_only_the_paired_phone(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 5, 20, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    approvals = HouseholdApprovals(factory, clock=clock)
    code = await approvals.issue_code(business_id, ids["Cam"], "Cam's iPhone")
    app = FastAPI()
    app.include_router(create_household_approval_router(approvals, push_key="PUBLIC"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        assert (
            await api.post("/v1/household/approve/pair", json={"code": "AAAA-AAAA"})
        ).status_code == 404
        token = (await api.post("/v1/household/approve/pair", json={"code": code.token})).json()[
            "token"
        ]
        key = {"Authorization": f"Bearer {token}"}
        assert (await api.get("/v1/household/approve")).status_code == 401
        asked = await approvals.request(business_id, ids["Cam"], "Test", source="text")
        shown = (await api.get("/v1/household/approve", headers=key)).json()
        assert shown["push_key"] == "PUBLIC" and shown["label"] == "Cam's iPhone"
        [request] = shown["requests"]
        assert request["what"] == "Test" and asked.number in request["choices"]
        bad = await api.post(
            "/v1/household/approve/subscription", headers=key,
            json={"endpoint": "https://evil.example/x", "keys": {"p256dh": "k", "auth": "a"}},
        )  # fmt: skip
        assert bad.status_code == 422
        ok = await api.post(
            "/v1/household/approve/subscription", headers=key,
            json={"endpoint": APPLE, "keys": {"p256dh": P256DH, "auth": AUTH}},
        )  # fmt: skip
        assert ok.status_code == 204
        assert (
            await api.post(f"/v1/household/approve/{uuid4()}", headers=key, json={"pick": 1})
        ).status_code == 404
        decided = await api.post(
            f"/v1/household/approve/{asked.id}", headers=key, json={"pick": asked.number}
        )
        assert decided.json() == {"outcome": "approved"}
    assert await HouseholdCalendar(factory, clock=clock).members(business_id)
