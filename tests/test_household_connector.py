"""Oma's read-only connector: its own sign-in per assistant, a checklist that
starts off, short text, logged and rate-limited reads, nothing private."""

import base64
import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.config import HouseholdConnectorSettings
from gvas.interfaces.http.app import create_app
from gvas.interfaces.http.connector import create_household_connector_router
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.connector import HouseholdConnector
from gvas.scheduling.household.groceries import HouseholdGroceries
from gvas.scheduling.household.records import HouseholdConnectorReadRecord
from scheduling_fixtures import Clock
from test_household_calendar import household

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "made-up-verifier-" + "x" * 40


def challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def sign_in(
    api: httpx.AsyncClient, connector: HouseholdConnector, business_id: UUID, label: str
) -> tuple[UUID, str]:
    registered = await api.post(
        "/oauth/register", json={"client_name": label, "redirect_uris": [CALLBACK]}
    )
    assert registered.status_code == 201
    client_id = registered.json()["client_id"]
    link_id, code = await connector.issue_code(business_id, label)
    asked = {
        "client_id": client_id, "redirect_uri": CALLBACK, "response_type": "code",
        "code_challenge": challenge(VERIFIER), "code_challenge_method": "S256", "state": "s1",
    }  # fmt: skip
    page = await api.get("/oauth/authorize", params=asked)
    assert page.status_code == 200 and "Connect code" in page.text
    sent = await api.post("/oauth/authorize", data=asked | {"code": code})
    assert sent.status_code == 302
    back = parse_qs(urlsplit(sent.headers["location"]).query)
    assert sent.headers["location"].startswith(CALLBACK + "?") and back["state"] == ["s1"]
    again = await api.post("/oauth/authorize", data=asked | {"code": code})
    assert again.status_code == 400  # a connect code works once
    token = await api.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": back["code"][0], "client_id": client_id,
              "redirect_uri": CALLBACK, "code_verifier": VERIFIER},
    )  # fmt: skip
    assert token.status_code == 200, token.text
    return link_id, token.json()["access_token"]


async def rpc(api: httpx.AsyncClient, key: str, method: str, params: object = None) -> dict:  # type: ignore[type-arg]
    sent = await api.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert sent.status_code == 200, sent.text
    return sent.json()["result"]  # type: ignore[no-any-return]


async def said(api: httpx.AsyncClient, key: str, tool: str) -> tuple[str, bool]:
    result = await rpc(api, key, "tools/call", {"name": tool, "arguments": {}})
    return result["content"][0]["text"], result["isError"]


@pytest.mark.asyncio
async def test_an_assistant_signs_in_and_reads_only_what_the_checklist_allows(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, ids = await household(factory, clock)
    chores = HouseholdChores(factory, clock=clock)
    await chores.add(business_id, "Take out the bins", member_id=ids["Cam"])
    clock.advance(timedelta(seconds=1))
    await chores.add(business_id, "Call the vet at 555-201-3344", member_id=ids["Family"])
    await chores.add(
        business_id, "Emily's own secret", member_id=ids["Emily"], private_to=ids["Emily"]
    )
    clock.advance(timedelta(seconds=1))
    await chores.add(business_id, "Text Sam 555\u2011201\u20113344", member_id=ids["Family"])
    await HouseholdGroceries(factory, clock=clock).add(
        business_id, ["Milk", "100\u2013150 g of Parmesan"], by="Text"
    )
    connector = HouseholdConnector(factory, clock=clock)
    ticks = iter(range(10_000))
    app = create_app(
        routers=(
            create_household_connector_router(
                connector, public_url="https://oma.example", reads_per_hour=4,
                monotonic=lambda: float(next(ticks)),
            ),
        )
    )  # fmt: skip
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        refused = await api.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert refused.status_code == 401
        assert (
            "https://oma.example/.well-known/oauth-protected-resource"
            in (refused.headers["www-authenticate"])
        )
        meta = (await api.get("/.well-known/oauth-authorization-server")).json()
        assert meta["token_endpoint"] == "https://oma.example/oauth/token"  # noqa: S105
        assert meta["code_challenge_methods_supported"] == ["S256"]
        evil = {"redirect_uris": ["https://evil.example/cb"]}
        bad = await api.post("/oauth/register", json=evil)
        assert bad.status_code == 400

        claude, key = await sign_in(api, connector, business_id, "Claude")
        assert (await rpc(api, key, "initialize", {"protocolVersion": "2025-06-18"}))[
            "protocolVersion"
        ] == "2025-06-18"
        # Everything starts off: no tools, and a direct call is refused (and logged).
        assert (await rpc(api, key, "tools/list"))["tools"] == []
        assert await said(api, key, "oma_chores") == (
            "The household hasn't turned this on for assistants.",
            True,
        )

        await connector.allow(business_id, "chores", True)
        tools = (await rpc(api, key, "tools/list"))["tools"]
        assert [t["name"] for t in tools] == ["oma_chores"]
        assert tools[0]["annotations"]["readOnlyHint"] is True
        assert await said(api, key, "oma_chores") == (
            "- Cam: Take out the bins\n- Family: Call the vet at [number]\n"
            "- Family: Text Sam [number]",
            False,
        )
        assert (await said(api, key, "oma_shopping_list"))[1] is True
        await connector.allow(business_id, "shopping", True)
        assert await said(api, key, "oma_shopping_list") == (
            "- Milk\n- 100\u2013150 g of Parmesan",
            False,
        )
        # Rate-limited per assistant: the fifth read this hour is refused.
        assert await said(api, key, "oma_chores") == (
            "Too many reads this hour; try again later.",
            True,
        )

        # A second assistant has its own sign-in; revoking one leaves the other.
        other, other_key = await sign_in(api, connector, business_id, "ChatGPT")
        assert await connector.revoke(business_id, claude)
        gone = await api.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={"Authorization": f"Bearer {key}"},
        )
        assert gone.status_code == 401
        assert (await said(api, other_key, "oma_shopping_list"))[1] is False

    async with factory() as session:
        logged = await session.execute(
            select(HouseholdConnectorReadRecord.outcome, func.count())
            .where(HouseholdConnectorReadRecord.business_id == business_id)
            .group_by(HouseholdConnectorReadRecord.outcome)
        )
        assert dict(logged.all()) == {"off": 2, "ok": 3, "limited": 1}  # type: ignore[arg-type]
    assert [(link.label, link.connected) for link in await connector.links(business_id)] == [
        ("Claude", True),
        ("ChatGPT", True),
    ]


@pytest.mark.asyncio
async def test_a_sign_in_code_needs_the_matching_pkce_verifier_and_works_once(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, _ = await household(factory, clock)
    connector = HouseholdConnector(factory, clock=clock)
    client_id = await connector.register("Claude", [CALLBACK])
    _, code = await connector.issue_code(business_id, "Claude")
    grant = await connector.grant(
        code, client_id=client_id, redirect_uri=CALLBACK, challenge=challenge(VERIFIER)
    )
    assert grant is not None
    assert (
        await connector.exchange(grant, client_id=client_id, redirect_uri=CALLBACK,
                                 verifier="wrong")
        is None
    )  # fmt: skip
    assert (
        await connector.exchange(grant, client_id=client_id, redirect_uri=CALLBACK,
                                 verifier=VERIFIER)
        is None
    )  # fmt: skip


def test_the_connector_is_off_by_default() -> None:
    settings = HouseholdConnectorSettings(_env_file=None)
    assert not settings.enabled
    assert settings.hosts == {"claude.ai", "claude.com"}


@pytest.mark.asyncio
async def test_without_a_public_address_the_sign_in_is_advertised_over_https() -> None:
    app = create_app(routers=(create_household_connector_router(HouseholdConnector(None)),))  # type: ignore[arg-type]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://oma.example"
    ) as api:
        meta = (await api.get("/.well-known/oauth-protected-resource")).json()
    assert meta["resource"] == "https://oma.example/mcp"
    assert meta["authorization_servers"] == ["https://oma.example"]
