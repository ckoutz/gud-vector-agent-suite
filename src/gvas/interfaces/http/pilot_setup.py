"""The pilot family's own setup page: its key (from the one-time signup code,
in the Authorization header) adds people, their Telegram Start links, home,
chores and a screen pairing code, for that family only."""

import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from gvas.infrastructure.stripe.signature import SIGNATURE_HEADER, StripeSignatureError
from gvas.infrastructure.telegram.links import INVITE_DAYS, TelegramLinks
from gvas.pilot.families import PilotFamilies
from gvas.pilot.payments import PilotPaymentPayloadError, PilotPayments
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.routines import HouseholdChoreRules
from gvas.scheduling.household.weather import HomePlace, HouseholdWeather, WeatherUnavailableError

_NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_ZIP = re.compile(r"^[0-9]{5}$")
MAX_MEMBERS = 10
MAX_CHORES = 30
MAX_EVENT_BYTES = 256 * 1024

FindZip = Callable[[str], Awaitable[HomePlace | None]]


class JoinIn(BaseModel):
    code: str = Field(max_length=64)


class JoinOut(BaseModel):
    key: str


class MemberIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    color: str | None = None
    time_zone: str = "America/Los_Angeles"


class MemberOut(BaseModel):
    id: UUID
    name: str
    color: str | None
    is_group: bool


class ChoreIn(BaseModel):
    text: str = Field(min_length=1, max_length=120)
    kind: str = "fixed"
    people: list[UUID] = Field(min_length=1, max_length=10)
    weekdays: int = Field(ge=1, le=127)


class ChoreOut(BaseModel):
    id: UUID
    text: str
    kind: str
    people: list[UUID]
    weekdays: int


class HomeIn(BaseModel):
    zip: str


class SetupOut(BaseModel):
    name: str
    members: list[MemberOut]
    place: str | None
    chores: list[ChoreOut]
    telegram_bot: str
    #: paid, unpaid, cancelled, or None before the first payment.
    payment_status: str | None = None
    #: Stripe's hosted page for this family ("" until payments are set up).
    payment_link: str = ""
    billing_portal_link: str = ""


class StartLinkOut(BaseModel):
    link: str
    days: int


class ScreenCodeOut(BaseModel):
    code: str


def create_pilot_setup_router(
    families: PilotFamilies,
    calendar: HouseholdCalendar,
    routines: HouseholdChoreRules,
    weather: HouseholdWeather,
    telegram: TelegramLinks,
    screens: HouseholdDisplayLinks,
    find_zip: FindZip,
    *,
    telegram_bot: str,
    payment_link: str = "",
    billing_portal_link: str = "",
    payments: PilotPayments | None = None,
    path: str = "/v1/pilot",
    join_misses_per_minute: int = 10,
    monotonic: Callable[[], float] = time.monotonic,
) -> APIRouter:
    router = APIRouter()
    misses: deque[float] = deque()

    async def family_of(authorization: str) -> UUID:
        scheme, _, key = authorization.partition(" ")
        found = await families.family(key.strip()) if scheme.lower() == "bearer" else None
        if found is None:
            raise HTTPException(
                401,
                "This setup link isn't working. Ask Cameron for a new one.",
                headers=_NO_STORE | {"WWW-Authenticate": "Bearer"},
            )
        return found

    async def members(family: UUID) -> list[MemberOut]:
        return [
            MemberOut(id=m.id, name=m.name, color=m.color, is_group=m.is_group)
            for m in await calendar.members(family)
        ]

    @router.post(path + "/join", response_model=JoinOut)
    async def join(body: JoinIn, response: Response) -> JoinOut:
        response.headers.update(_NO_STORE)
        now = monotonic()
        while misses and now - misses[0] > 60:
            misses.popleft()
        if len(misses) >= join_misses_per_minute:
            raise HTTPException(429, "Too many tries; wait a minute.", headers=_NO_STORE)
        key = await families.join(body.code.strip())
        if key is None:
            misses.append(now)
            raise HTTPException(404, "That signup link was used or has run out.", headers=_NO_STORE)
        return JoinOut(key=key)

    @router.get(path + "/setup", response_model=SetupOut)
    async def setup(response: Response, authorization: Annotated[str, Header()] = "") -> SetupOut:
        response.headers.update(_NO_STORE)
        family = await family_of(authorization)
        place = await weather.place(family)
        return SetupOut(
            name=await families.name(family),
            members=await members(family),
            place=place.name if place else None,
            chores=[
                ChoreOut(
                    id=r.id, text=r.text, kind=r.kind, people=list(r.people), weekdays=r.weekdays
                )
                for r in await routines.rules(family)
            ],  # fmt: skip
            telegram_bot=telegram_bot,
            payment_status=await families.payment(family),
            payment_link=(
                f"{payment_link}?{urlencode({'client_reference_id': str(family)})}"
                if payment_link
                else ""
            ),
            billing_portal_link=billing_portal_link,
        )

    @router.post(path + "/setup/members", response_model=MemberOut, status_code=201)
    async def add_member(
        body: MemberIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> MemberOut:
        response.headers.update(_NO_STORE)
        family = await family_of(authorization)
        name = " ".join(body.name.split())
        if not name:
            raise HTTPException(422, "Give the person a name.", headers=_NO_STORE)
        if body.color is not None and not _COLOR.match(body.color):
            raise HTTPException(422, "Pick a colour.", headers=_NO_STORE)
        try:
            ZoneInfo(body.time_zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(422, "Pick a time zone.", headers=_NO_STORE) from None
        if len(await calendar.members(family)) >= MAX_MEMBERS:
            raise HTTPException(422, "That's the most people for the pilot.", headers=_NO_STORE)
        member = await calendar.add_member(
            family, name=name, time_zone=body.time_zone, color=body.color
        )
        await families.open_calendars(family)
        return MemberOut(id=member, name=name, color=body.color, is_group=False)

    @router.post(path + "/setup/members/{member_id}/telegram", response_model=StartLinkOut)
    async def start_link(
        member_id: UUID, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> StartLinkOut:
        response.headers.update(_NO_STORE)
        family = await family_of(authorization)
        if not telegram_bot:
            raise HTTPException(503, "Telegram isn't set up yet.", headers=_NO_STORE)
        try:
            code = await telegram.invite(family, member_id)
        except ValueError:
            raise HTTPException(404, "No such person in your family.", headers=_NO_STORE) from None
        return StartLinkOut(link=f"https://t.me/{telegram_bot}?start={code}", days=INVITE_DAYS)

    @router.put(path + "/setup/home", status_code=204)
    async def home(
        body: HomeIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> None:
        response.headers.update(_NO_STORE)
        family = await family_of(authorization)
        if not _ZIP.match(body.zip.strip()):
            raise HTTPException(422, "Type a 5-digit ZIP code.", headers=_NO_STORE)
        try:
            place = await find_zip(body.zip.strip())
        except WeatherUnavailableError:
            raise HTTPException(
                503, "Couldn't look that up; try again.", headers=_NO_STORE
            ) from None
        if place is None:
            raise HTTPException(422, "I couldn't find that ZIP code.", headers=_NO_STORE)
        await weather.set_place(family, place)

    @router.post(path + "/setup/chores", response_model=ChoreOut, status_code=201)
    async def add_chore(
        body: ChoreIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> ChoreOut:
        response.headers.update(_NO_STORE)
        family = await family_of(authorization)
        if len(await routines.rules(family)) >= MAX_CHORES:
            raise HTTPException(422, "That's the most chores for the pilot.", headers=_NO_STORE)
        try:
            rule = await routines.add(
                family, body.text, kind=body.kind, people=body.people, weekdays=body.weekdays
            )
        except ValueError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return ChoreOut(
            id=rule, text=" ".join(body.text.split()), kind=body.kind, people=body.people,
            weekdays=body.weekdays,
        )  # fmt: skip

    @router.delete(path + "/setup/chores/{rule_id}", status_code=204)
    async def remove_chore(
        rule_id: UUID, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> None:
        response.headers.update(_NO_STORE)
        family = await family_of(authorization)
        if not await routines.remove(family, rule_id):
            raise HTTPException(404, "No such chore.", headers=_NO_STORE)

    @router.post(path + "/setup/screen", response_model=ScreenCodeOut)
    async def screen_code(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> ScreenCodeOut:
        response.headers.update(_NO_STORE)
        family = await family_of(authorization)
        issued = await screens.issue_code(family, "Counter")
        return ScreenCodeOut(code=issued.token)

    if payments is not None:

        @router.post(path + "/stripe/webhook")
        async def stripe_webhook(request: Request) -> JSONResponse:
            if int(request.headers.get("content-length") or 0) > MAX_EVENT_BYTES:
                return JSONResponse({"status": "too_large"}, status_code=413)
            # Read with a cap: an unsigned sender may leave out Content-Length.
            body = b""
            async for chunk in request.stream():
                body += chunk
                if len(body) > MAX_EVENT_BYTES:
                    return JSONResponse({"status": "too_large"}, status_code=413)
            try:
                changed = await payments.handle(body, request.headers.get(SIGNATURE_HEADER))
            except StripeSignatureError:
                return JSONResponse({"status": "invalid_signature"}, status_code=400)
            except PilotPaymentPayloadError:
                return JSONResponse({"status": "invalid_payload"}, status_code=400)
            return JSONResponse({"status": "recorded" if changed else "ignored"})

    return router
