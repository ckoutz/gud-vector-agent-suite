"""A pilot family signs up once with its code, then sets itself up: people,
their Telegram Start links, home, chores and a screen code, for that
family only."""

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.infrastructure.stripe.signature import StripeWebhookVerifier
from gvas.infrastructure.telegram.links import TelegramLinks
from gvas.interfaces.household_setup import main as household_setup
from gvas.interfaces.http.pilot_setup import create_pilot_setup_router
from gvas.pilot.families import PilotFamilies
from gvas.pilot.payments import PilotPayments
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.routines import HouseholdChoreRules
from gvas.scheduling.household.weather import HomePlace, HouseholdWeather

BOT = "oma_pilot_bot"


async def find_zip(zip_code: str) -> HomePlace | None:
    return HomePlace("Pine Valley", 37.9, -122.0) if zip_code == "95000" else None


STRIPE_SECRET = "whsec_pilot_test"  # noqa: S105
PAY = "https://buy.stripe.com/test_abc"


def stripe_post(
    event: dict[str, object], *, secret: str = STRIPE_SECRET
) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(event).encode()
    now = str(int(time.time()))
    mac = hmac.new(secret.encode(), now.encode() + b"." + body, hashlib.sha256).hexdigest()
    return body, {"Stripe-Signature": f"t={now},v1={mac}", "Content-Type": "application/json"}


def event(
    kind: str, item: Mapping[str, object], created: int, *, live: bool = False
) -> dict[str, object]:
    return {"id": f"evt_{created}", "type": kind, "created": created, "livemode": live,
            "data": {"object": item}}  # fmt: skip


def client_for(factory: async_sessionmaker[AsyncSession]) -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(
        create_pilot_setup_router(
            PilotFamilies(factory),
            HouseholdCalendar(factory),
            HouseholdChoreRules(factory),
            HouseholdWeather(factory, None),
            TelegramLinks(factory),
            HouseholdDisplayLinks(factory),
            find_zip,
            telegram_bot=BOT,
            payment_link=PAY,
            payments=PilotPayments(PilotFamilies(factory), StripeWebhookVerifier(STRIPE_SECRET)),
        )
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://pilot")


async def joined(
    http: httpx.AsyncClient, families: PilotFamilies, name: str
) -> tuple[UUID, dict[str, str]]:
    invite = await families.invite(name)
    response = await http.post("/v1/pilot/join", json={"code": invite.code})
    assert response.status_code == 200
    return invite.business_id, {"Authorization": f"Bearer {response.json()['key']}"}


@pytest.mark.asyncio
async def test_a_signup_code_works_once_and_not_after_a_week(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    async with client_for(factory) as http:
        invite = await PilotFamilies(factory).invite("Lee family")
        first = await http.post("/v1/pilot/join", json={"code": invite.code})
        again = await http.post("/v1/pilot/join", json={"code": invite.code})
        assert first.status_code == 200 and again.status_code == 404
        late = PilotFamilies(factory, clock=lambda: datetime.now(UTC) - timedelta(days=8))
        old = await late.invite("Late family")
        assert (await http.post("/v1/pilot/join", json={"code": old.code})).status_code == 404
        assert (await http.get("/v1/pilot/setup")).status_code == 401
        bad = {"Authorization": "Bearer not-a-key"}
        assert (await http.get("/v1/pilot/setup", headers=bad)).status_code == 401


@pytest.mark.asyncio
async def test_a_family_sets_itself_up(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    async with client_for(factory) as http:
        family, key = await joined(http, PilotFamilies(factory), "Lee family")
        setup = (await http.get("/v1/pilot/setup", headers=key)).json()
        assert setup["name"] == "Lee family" and setup["telegram_bot"] == BOT
        assert [(m["name"], m["is_group"]) for m in setup["members"]] == [("Family", True)]

        added = await http.post(
            "/v1/pilot/setup/members", headers=key, json={"name": "Alex", "color": "#1d6b8f"}
        )
        assert added.status_code == 201
        alex = added.json()["id"]
        bad_color = await http.post(
            "/v1/pilot/setup/members", headers=key, json={"name": "Sam", "color": "red"}
        )
        assert bad_color.status_code == 422

        start = (await http.post(f"/v1/pilot/setup/members/{alex}/telegram", headers=key)).json()
        assert start["link"].startswith(f"https://t.me/{BOT}?start=")
        code = start["link"].rpartition("=")[2]
        linked = await TelegramLinks(factory).link(code, 1001, 1001)
        assert linked is not None and linked.business_id == family
        group = setup["members"][0]["id"]
        no_group = await http.post(f"/v1/pilot/setup/members/{group}/telegram", headers=key)
        assert no_group.status_code == 404

        assert (
            await http.put("/v1/pilot/setup/home", headers=key, json={"zip": "95000"})
        ).status_code == 204
        assert (
            await http.put("/v1/pilot/setup/home", headers=key, json={"zip": "00000"})
        ).status_code == 422
        assert (
            await http.put("/v1/pilot/setup/home", headers=key, json={"zip": "9500"})
        ).status_code == 422

        chore = await http.post(
            "/v1/pilot/setup/chores", headers=key,
            json={"text": "Take out the trash", "kind": "fixed", "people": [alex], "weekdays": 2},
        )  # fmt: skip
        assert chore.status_code == 201
        to_group = await http.post(
            "/v1/pilot/setup/chores", headers=key,
            json={"text": "Dishes", "kind": "fixed", "people": [group], "weekdays": 2},
        )  # fmt: skip
        assert to_group.status_code == 422

        screen = (await http.post("/v1/pilot/setup/screen", headers=key)).json()
        assert await HouseholdDisplayLinks(factory).redeem(screen["code"]) is not None

        done = (await http.get("/v1/pilot/setup", headers=key)).json()
        assert done["place"] == "Pine Valley"
        assert [c["text"] for c in done["chores"]] == ["Take out the trash"]
        assert (
            await http.delete(f"/v1/pilot/setup/chores/{chore.json()['id']}", headers=key)
        ).status_code == 204


@pytest.mark.asyncio
async def test_one_familys_key_never_reaches_another_family(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    families = PilotFamilies(factory)
    async with client_for(factory) as http:
        _, lee = await joined(http, families, "Lee family")
        _, kim = await joined(http, families, "Kim family")
        kims = await http.post("/v1/pilot/setup/members", headers=kim, json={"name": "Jo"})
        jo = kims.json()["id"]
        rule = await http.post(
            "/v1/pilot/setup/chores", headers=kim,
            json={"text": "Feed the cat", "kind": "fixed", "people": [jo], "weekdays": 1},
        )  # fmt: skip
        lees = (await http.get("/v1/pilot/setup", headers=lee)).json()
        assert [m["name"] for m in lees["members"]] == ["Family"] and lees["chores"] == []
        assert (
            await http.post(f"/v1/pilot/setup/members/{jo}/telegram", headers=lee)
        ).status_code == 404
        cross = await http.post(
            "/v1/pilot/setup/chores", headers=lee,
            json={"text": "Feed the cat", "kind": "fixed", "people": [jo], "weekdays": 1},
        )  # fmt: skip
        assert cross.status_code == 422
        assert (
            await http.delete(f"/v1/pilot/setup/chores/{rule.json()['id']}", headers=lee)
        ).status_code == 404


def test_pilot_commands_refuse_to_run_off_the_pilot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GVAS_PILOT_ENABLED", raising=False)
    with pytest.raises(SystemExit, match="pilot service"):
        household_setup(["pilot-invite", "--name", "Lee family"])
    with pytest.raises(SystemExit, match="pilot service"):
        household_setup(["pilot-families"])


def test_a_service_without_the_pilot_switch_has_no_pilot_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gvas.composition.production import build_production_runtime, load_production_settings
    from test_demo_mode import DEMO_ENVIRONMENT

    for name, value in DEMO_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    runtime = build_production_runtime(load_production_settings())
    paths = {getattr(route, "path", "") for route in runtime.app.routes}
    assert not any(path.startswith("/v1/pilot") or path.startswith("/telegram") for path in paths)


@pytest.mark.asyncio
async def test_stripe_events_set_only_that_familys_paid_status(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    families = PilotFamilies(factory)
    async with client_for(factory) as http:
        lee, lee_key = await joined(http, families, "Lee family")
        kim, kim_key = await joined(http, families, "Kim family")
        setup = (await http.get("/v1/pilot/setup", headers=lee_key)).json()
        assert setup["payment_status"] is None
        assert setup["payment_link"] == f"{PAY}?client_reference_id={lee}"

        async def send(kind: str, item: Mapping[str, object], created: int) -> str:
            body, headers = stripe_post(event(kind, item, created))
            response = await http.post("/v1/pilot/stripe/webhook", content=body, headers=headers)
            assert response.status_code == 200
            return str(response.json()["status"])

        paid = {"client_reference_id": str(lee), "payment_status": "paid",
                "subscription": "sub_lee", "customer": "cus_lee"}  # fmt: skip
        assert await send("checkout.session.completed", paid, 100) == "recorded"
        assert await families.payment(lee) == "paid" and await families.payment(kim) is None

        assert await send("invoice.payment_failed", {"subscription": "sub_lee"}, 200) == "recorded"
        assert await families.payment(lee) == "unpaid"
        # An older event that arrives late changes nothing.
        assert await send("invoice.paid", {"subscription": "sub_lee"}, 150) == "ignored"
        assert await families.payment(lee) == "unpaid"
        newer = {"parent": {"subscription_details": {"subscription": "sub_lee"}}}
        assert await send("invoice.paid", newer, 300) == "recorded"
        assert await families.payment(lee) == "paid"
        assert await send("customer.subscription.deleted", {"id": "sub_lee"}, 400) == "recorded"
        assert await families.payment(lee) == "cancelled"

        # A live-mode event doesn't count while payments are in test mode.
        body, headers = stripe_post(
            event("invoice.paid", {"subscription": "sub_lee"}, 450, live=True)
        )
        live = await http.post("/v1/pilot/stripe/webhook", content=body, headers=headers)
        assert live.json()["status"] == "ignored" and await families.payment(lee) == "cancelled"

        # Güd Vector's own checkouts and unknown subscriptions match no family.
        other = {"client_reference_id": None, "payment_status": "paid"}
        assert await send("checkout.session.completed", other, 500) == "ignored"
        assert await send("invoice.paid", {"subscription": "sub_other"}, 500) == "ignored"
        assert await families.payment(kim) is None
        assert (await http.get("/v1/pilot/setup", headers=kim_key)).json()["payment_status"] is None


@pytest.mark.asyncio
async def test_a_forged_stripe_event_is_refused(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    families = PilotFamilies(factory)
    async with client_for(factory) as http:
        lee, _ = await joined(http, families, "Lee family")
        item = {"client_reference_id": str(lee), "payment_status": "paid"}
        body, headers = stripe_post(
            event("checkout.session.completed", item, 100),
            secret="whsec_wrong",  # noqa: S106
        )
        response = await http.post("/v1/pilot/stripe/webhook", content=body, headers=headers)
        assert response.status_code == 400
        unsigned = await http.post("/v1/pilot/stripe/webhook", content=body)
        assert unsigned.status_code == 400
        assert await families.payment(lee) is None
