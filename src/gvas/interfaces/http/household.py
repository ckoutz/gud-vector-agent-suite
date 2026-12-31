"""Household routes: the counter screen's read-only view (opened by a
display key in the Authorization header, never the address), and the page
Google sends the family account back to after the read-only sign-in."""

import base64
import logging
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from html import escape
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, HTTPException, Path, Query, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from gvas.domain.owner import CalendarConnectError
from gvas.infrastructure.google_calendar import GoogleVisitWriter
from gvas.infrastructure.household_google import HouseholdGoogleConnect
from gvas.scheduling.household.approvals import (
    ApprovalError,
    Device,
    HouseholdApprovals,
    PushSubscription,
)
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import Chore, HouseholdChores
from gvas.scheduling.household.day_stickers import (
    DaySticker,
    DayStickerError,
    HouseholdDayStickers,
)
from gvas.scheduling.household.dinner import DinnerRound, HouseholdDinner, Prefs
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.display_events import (
    KEPT_OFF_SCREEN,
    DisplayEventError,
    HouseholdDisplayEvents,
)
from gvas.scheduling.household.flight_route import HouseholdFlightRoutes
from gvas.scheduling.household.flights import FlightError, HouseholdFlights, searched_for
from gvas.scheduling.household.groceries import Grocery, GroceryError, HouseholdGroceries
from gvas.scheduling.household.house import (
    DAYS,
    HouseError,
    HouseholdHouse,
    HouseJob,
    HouseProfile,
)
from gvas.scheduling.household.house_details import (
    LEAD_NOTE,
    ROUGH,
    cost_says,
    detail,
    from_report,
    lead_flag,
    line,
    trade_of,
    who_says,
)
from gvas.scheduling.household.house_jobs import CAVEAT, FIX
from gvas.scheduling.household.house_pros import (
    RELIABILITY,
    HouseholdHousePros,
    ProList,
    ProLookupError,
    draft,
    needs_pro,
)
from gvas.scheduling.household.morning import HouseholdMorning
from gvas.scheduling.household.pictures import Card, HouseholdPictures, PictureError
from gvas.scheduling.household.reminders import (
    HouseholdReminders,
    may_edit_calendar,
    may_write_calendar,
)
from gvas.scheduling.household.routines import ChoreDay, HouseholdChoreRules
from gvas.scheduling.household.screen import (
    PALETTE,
    BoardLayout,
    HouseholdScreen,
    ScreenError,
    ScreenValues,
    StatusTag,
)
from gvas.scheduling.household.timers import HouseholdTimers, Timer, TimerError
from gvas.scheduling.household.voice import (
    ASKS_PER_HOUR,
    MAX_AUDIO_BYTES,
    SAMPLE,
    STREAM_RATE,
    VOICE_THREAD_SECONDS,
    VOICE_TURNS,
    HouseholdVoice,
    StreamingSpeech,
)
from gvas.scheduling.household.weather import HouseholdWeather, Weather

_NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}

logger = logging.getLogger(__name__)


class MemberOut(BaseModel):
    id: str
    name: str
    color: str | None
    is_group: bool
    # False while the person's own calendar can't take new events yet.
    own_calendar: bool = True
    # False for a pet: no chores or to-dos go to them.
    does_chores: bool = True


class EventOut(BaseModel):
    id: str
    member_id: str
    title: str
    all_day: bool
    #: ``YYYY-MM-DD`` (end exclusive) for all-day events, else an instant.
    start: str
    end: str
    block: str | None
    #: The status tag this all-day event puts on the day.
    tag: str | None = None
    #: Address and notes, shown only in the detail card.
    location: str = ""
    notes: str = ""
    #: The screen may edit or delete it (Family and allowed calendars only).
    editable: bool = False
    #: Its Google id, for edit and delete (only when editable).
    ref: str | None = None


class TagOut(BaseModel):
    """A status tag: an all-day event whose title starts with ``trigger``
    rings and fills the day of ``member_id`` (None: everyone's)."""

    id: str
    name: str
    trigger: str
    member_id: str | None
    color: str
    enabled: bool
    away: bool

    @classmethod
    def of(cls, tag: StatusTag) -> "TagOut":
        return cls(
            id=str(tag.id), name=tag.name, trigger=tag.trigger,
            member_id=str(tag.member_id) if tag.member_id else None, color=tag.color,
            enabled=tag.enabled, away=tag.away,
        )  # fmt: skip


class TagIn(BaseModel):
    name: str
    trigger: str
    member_id: UUID | None = None
    color: str
    enabled: bool = True
    away: bool = False


class ColorIn(BaseModel):
    color: str


class ChangeOut(BaseModel):
    at: datetime
    by: str
    what: str


class SettingsOut(BaseModel):
    """Everything the Settings screen shows. Colours are day-mode shades
    from ``palette`` (hex to name)."""

    values: ScreenValues
    tags: list[TagOut]
    members: list[MemberOut]
    palette: dict[str, str]
    changes: list[ChangeOut]
    #: Whether Oma asks YES before small changes by text (Off: she just does them).
    ask_yes: bool = False
    #: Whether Oma texts the morning summary and her own nudges (On: she does).
    morning_texts: bool = True


class AskYesIn(BaseModel):
    on: bool


class RingOut(BaseModel):
    member_id: str
    block: str


class ChoreOut(BaseModel):
    id: str
    member_id: str | None
    text: str
    done_at: datetime | None
    added_here: bool = False
    due_on: date | None = None

    @classmethod
    def of(cls, chore: Chore) -> "ChoreOut":
        member = str(chore.member_id) if chore.member_id else None
        return cls(
            id=str(chore.id), member_id=member, text=chore.text, done_at=chore.done_at,
            added_here=chore.added_here, due_on=chore.due_on,
        )  # fmt: skip


class NewEventIn(BaseModel):
    title: str
    day: date
    #: Local start time; null for all day.
    time: dt_time | None = None
    minutes: int = 60
    #: Whose calendar; null for the Family calendar.
    member_id: UUID | None = None
    #: Google's location and description, so phones show them too.
    location: str = ""
    notes: str = ""


class EventRefIn(BaseModel):
    """An event the screen shows: its calendar's member and its Google id."""

    member_id: UUID
    ref: str


class EventEditIn(EventRefIn):
    title: str
    day: date
    time: dt_time | None = None
    minutes: int = 60
    location: str = ""
    notes: str = ""


class StatusClearIn(EventRefIn):
    """A status (all-day event) to take off: just ``day``, or the whole range."""

    day: date | None = None


class StatusClearOut(BaseModel):
    undo: UUID
    title: str


class EventEditOut(BaseModel):
    when: str


class NewEventOut(BaseModel):
    id: str
    calendar: str
    title: str
    when: str
    undo_until: datetime


class ChoreIn(BaseModel):
    member_id: UUID
    text: str
    #: A to-do due that day shows under Due soon.
    due_on: date | None = None


class RoutineOut(BaseModel):
    """Today's recurring chore, for the side column."""

    id: str
    member_id: str | None
    text: str
    note: str
    done_at: datetime | None

    @classmethod
    def of(cls, chore: ChoreDay) -> "RoutineOut":
        member = str(chore.member_id) if chore.member_id else None
        return cls(
            id=str(chore.id), member_id=member, text=chore.text, note=chore.note,
            done_at=chore.done_at,
        )  # fmt: skip


class ChoreTick(BaseModel):
    done: bool


class ChoreEdit(BaseModel):
    text: str = Field(min_length=1, max_length=400)


class PairIn(BaseModel):
    code: str


class PairOut(BaseModel):
    token: str


class WeatherHourOut(BaseModel):
    at: datetime
    temp: int
    rain: int
    condition: str
    icon: str


class WeatherDayOut(BaseModel):
    day: date
    high: int
    low: int
    rain: int
    condition: str
    icon: str
    sunrise: datetime | None = None
    sunset: datetime | None = None


class WeatherOut(BaseModel):
    """Degrees Fahrenheit; ``rain`` is the chance of rain in percent."""

    place: str
    temp: int
    condition: str
    icon: str
    is_day: bool
    hours: list[WeatherHourOut]
    days: list[WeatherDayOut]

    @classmethod
    def of(cls, weather: Weather, zone: ZoneInfo, now: datetime) -> "WeatherOut":
        """Hours for today and tomorrow as of ``now``, even from an older forecast."""

        today = now.astimezone(zone).date()
        hours = [h for h in weather.hours
                 if today <= h.at.astimezone(zone).date() <= today + timedelta(days=1)]  # fmt: skip
        return cls(
            place=weather.place, temp=weather.temp, condition=weather.condition,
            icon=weather.icon, is_day=weather.is_day,
            hours=[WeatherHourOut(at=h.at, temp=h.temp, rain=h.rain, condition=h.condition,
                                  icon=h.icon) for h in hours],
            days=[WeatherDayOut(day=d.day, high=d.high, low=d.low, rain=d.rain,
                                condition=d.condition, icon=d.icon, sunrise=d.sunrise,
                                sunset=d.sunset) for d in weather.days],
        )  # fmt: skip


class CardOut(BaseModel):
    id: str
    member_id: str | None
    kind: str
    title: str
    note: str
    has_image: bool
    width: int
    height: int
    event_day: date | None
    pinned: bool
    on_shelf: bool
    created_at: datetime
    # The id of the picture on the card's back (fetched like a card's own).
    back: str | None = None
    paper: bool = False

    @classmethod
    def of(cls, card: Card) -> "CardOut":
        return cls(
            id=str(card.id), member_id=str(card.member_id) if card.member_id else None,
            kind=card.kind, title=card.title, note=card.note, has_image=card.has_image,
            width=card.width, height=card.height, paper=card.paper, event_day=card.event_day,
            pinned=card.pinned, on_shelf=card.on_shelf, created_at=card.created_at,
            back=str(card.back) if card.back else None,
        )  # fmt: skip


class RemovedCardOut(CardOut):
    #: When it came off the board; it can be put back for 30 days.
    down_at: datetime


class FlightIn(BaseModel):
    flight: str = Field(min_length=2, max_length=20)


class FlightOut(BaseModel):
    callsign: str
    day: date


class AirportOut(BaseModel):
    code: str
    name: str
    city: str
    latitude: float
    longitude: float
    timezone: str | None = None


class NextLegOut(BaseModel):
    """The plane's next planned leg after landing (the plane's, maybe not Cam's)."""

    id: str
    ident: str
    origin: str
    destination: str
    leaves_at: datetime
    timezone: str | None = None


class HideLegIn(BaseModel):
    id: str = Field(min_length=1, max_length=80)


class FlightRouteOut(BaseModel):
    """FlightAware's route for today's flight, asked for only when the plane is tapped."""

    #: "connected", "key not accepted" or "not set up" (shown as "FlightAware: …").
    status: str = "not set up"
    note: str | None = None
    origin: AirportOut | None = None
    destination: AirportOut | None = None
    departed_at: datetime | None = None
    leaves_at: datetime | None = None
    flightaware_eta: datetime | None = None
    updated_at: datetime | None = None
    #: Worked out from the free position when `estimated`, else FlightAware's.
    eta: datetime | None = None
    percent: int | None = None
    estimated: bool = False
    landed: bool = False
    lookups_this_month: int = 0
    next_leg: NextLegOut | None = None


class LiveFlightOut(BaseModel):
    """Where Cam's plane is, from free OpenSky data; route and arrival aren't in it."""

    flight: FlightOut | None = None
    #: False when no tracker sees the plane right now (not up yet, or out of range).
    found: bool = False
    #: False when no flight tracker answered the last lookup.
    reachable: bool = True
    #: The names the plane was looked for under when it wasn't found.
    tried: list[str] = []
    airborne: bool = False
    altitude_ft: int | None = None
    speed_kt: int | None = None
    heading: int | None = None
    latitude: float | None = None
    longitude: float | None = None
    seen_at: datetime | None = None


class TimerOut(BaseModel):
    id: str
    label: str
    seconds: int
    ends_at: datetime
    #: Who gets a text when it ends.
    texts: list[str] = []

    @classmethod
    def of(cls, timer: Timer) -> "TimerOut":
        return cls(
            id=str(timer.id), label=timer.label, seconds=timer.seconds, ends_at=timer.ends_at
        )


class GroceryOut(BaseModel):
    id: str
    text: str
    done_at: datetime | None

    @classmethod
    def of(cls, item: Grocery) -> "GroceryOut":
        return cls(id=str(item.id), text=item.text, done_at=item.done_at)


class VoiceOut(BaseModel):
    heard: str
    reply: str
    #: Oma saying ``reply``, base64 MP3; empty when speech is unavailable.
    audio: str
    #: ``audio`` is left empty: the screen fetches it from /voice/say as it's made.
    stream: bool = False


class VoiceText(BaseModel):
    text: str = Field(max_length=300)


class VoiceSay(BaseModel):
    #: The whole reply at once (base64 MP3), when playing it as it came failed.
    whole: bool = False


class GroceryIn(BaseModel):
    text: str = Field(max_length=200)


class TimerIn(BaseModel):
    label: str = Field(default="", max_length=60)
    seconds: int
    #: Members to text when it ends (only those who said YES to texts are).
    text_to: list[UUID] = Field(default=[], max_length=8)


class TimerPersonOut(BaseModel):
    id: str
    name: str
    #: Whether this person may get texts (said YES); if not, the screen says so.
    texts: bool


class DinnerIdeaOut(BaseModel):
    title: str
    minutes: int
    new: bool


class DinnerOut(BaseModel):
    round: int
    state: str
    options: list[DinnerIdeaOut]
    #: Member id -> 1..3, 0 for none of them; the people who vote, by id.
    votes: dict[str, int]
    voters: dict[str, str]
    tonight: str | None
    said: str

    @classmethod
    def of(cls, plan: DinnerRound) -> "DinnerOut":
        return cls(
            round=plan.round, state=plan.state,
            options=[DinnerIdeaOut(title=i.title, minutes=i.minutes, new=i.new)
                     for i in plan.options],
            votes={str(k): v for k, v in plan.votes.items()},
            voters={str(k): v for k, v in plan.voters.items()},
            tonight=plan.tonight.title if plan.tonight else None, said=plan.said,
        )  # fmt: skip


class DinnerVoteIn(BaseModel):
    member_id: UUID
    #: 1..3, 0 for none of them, -1 for "just pick for us".
    pick: int = Field(ge=-1, le=3)
    #: The round the screen showed; a tap on ideas already replaced is refused (409).
    round: int | None = None


class DinnerPersonIn(BaseModel):
    member_id: UUID
    diet: str = Field(default="", max_length=500)
    dislikes: str = Field(default="", max_length=500)
    favourites: str = Field(default="", max_length=2000)
    minutes: int = Field(default=45, ge=10, le=240)


class HouseRowOut(BaseModel):
    key: str
    name: str
    due_on: date
    done: bool
    #: Who does it and a rough cost, e.g. "Pro (Plumber), $250-500".
    line: str = ""


class HouseJobOut(BaseModel):
    key: str
    name: str
    group: str
    on: bool
    every_months: int
    usual_months: int
    typical: str
    reason: str
    source: str
    one_time_fix: bool
    hint: str
    last_done: date | None
    done_by: str
    fixed: bool | None
    due_on: date | None
    snoozed_until: date | None
    state: str
    how: str = ""
    #: Materials only, and hired (rough 2026 estimates).
    diy_cost: str = ""
    hired_cost: str = ""
    cost: str = ""
    #: "DIY", or the licensed pro and license type.
    who: str = ""
    line: str = ""
    #: Possible lead or asbestos (a pre-1978 house).
    lead: bool = False
    #: From a report on the house (an inspection, roof, termite or sewer).
    report: bool = False
    #: The trade Oma can look up local pros for; empty for DIY jobs.
    trade: str = ""
    #: A request to a business he can copy and send himself.
    draft: str = ""

    @classmethod
    def of(cls, job: HouseJob, profile: HouseProfile | None = None) -> "HouseJobOut":
        item = job.item
        profile = profile or HouseProfile()
        d, trade = detail(item), trade_of(item)
        pro = needs_pro(item)
        return cls(
            key=item.key, name=item.name, group=item.group, on=job.on, every_months=job.every,
            usual_months=item.every, typical=item.typical, reason=item.reason,
            source=item.source, one_time_fix=item.kind == FIX, hint=item.hint,
            last_done=job.last_done, done_by=job.done_by, fixed=job.fixed, due_on=job.due_on,
            snoozed_until=job.snoozed_until, state=job.state, how=d.how, diy_cost=d.diy,
            hired_cost=d.hired, cost=cost_says(item), who=who_says(item),
            line=line(item, profile.built), lead=lead_flag(item, profile.built),
            report=from_report(item), trade=trade.key if trade and pro else "",
            draft=draft(item, profile) if pro else "",
        )  # fmt: skip


class HouseProfileIO(BaseModel):
    zip: str = Field(default="", max_length=10)
    kind: str = Field(default="", max_length=80)
    built: int | None = Field(default=None, ge=1800, le=2100)
    basement: bool | None = None
    garage: str = Field(default="", max_length=80)
    appliances: list[str] = Field(default=[], max_length=30)
    diy: Literal["none", "some", "handy"] = "some"
    costs: Literal["both", "diy", "hired"] = "both"
    notes: str = Field(default="", max_length=500)
    saved: bool = False

    @classmethod
    def of(cls, p: HouseProfile) -> "HouseProfileIO":
        return cls(zip=p.zip, kind=p.kind, built=p.built, basement=p.basement, garage=p.garage,
                   appliances=list(p.appliances), diy=p.diy, costs=p.costs,
                   notes=p.notes, saved=p.saved)  # fmt: skip


class ProOut(BaseModel):
    name: str
    website: str
    phone: str
    license: str
    why: str


class ProsOut(BaseModel):
    trade: str
    name: str
    license: str
    check: str
    near: str
    found_on: date
    pros: list[ProOut]

    @classmethod
    def of(cls, found: ProList) -> "ProsOut":
        t = found.trade
        return cls(
            trade=t.key, name=t.name, license=t.license, check=t.check, near=found.near,
            found_on=found.found_on, pros=[ProOut(**p.__dict__) for p in found.pros],
        )  # fmt: skip


class HouseOut(BaseModel):
    on: bool
    #: Monday 0 ... Sunday 6.
    day: int
    days: list[str]
    caveat: str
    old_house: str
    groups: dict[str, str]
    jobs: list[HouseJobOut]
    profile: HouseProfileIO = HouseProfileIO()
    rough: str = ROUGH
    lead_note: str = LEAD_NOTE
    reliability: str = RELIABILITY
    #: Whether Oma can look up local pros (an OpenAI key is set).
    can_find_pros: bool = False
    #: Each trade's last lookup, kept 90 days.
    pros: dict[str, ProsOut] = {}


class HouseSettingsIn(BaseModel):
    on: bool | None = None
    day: int | None = Field(default=None, ge=0, le=6)


class HouseJobIn(BaseModel):
    on: bool | None = None
    every_months: int | None = Field(default=None, ge=1, le=240)
    last_done: date | None = None
    #: True clears when it was last done.
    clear_done: bool = False
    #: A one-time fix: True Fixed (date not known), False not fixed after all.
    fixed: bool | None = None


class HouseTickIn(BaseModel):
    done: bool


class DinnerSetupIO(BaseModel):
    people: list[DinnerPersonIn]
    #: Weekday "0" (Monday) to "6" -> member id of who cooks.
    cooks: dict[str, UUID] = {}
    staples: list[str] = []


class MyStickerOut(BaseModel):
    id: UUID
    title: str
    width: int
    height: int
    #: Its Ours tab (one of ``sticker_categories``).
    category: str = "Other"


class StickerCategoryIn(BaseModel):
    category: str = Field(min_length=1, max_length=40)


class StickerCategoriesIn(BaseModel):
    action: Literal["add", "rename", "drop"]
    category: str = Field(min_length=1, max_length=40)
    new_name: str = Field(default="", max_length=40)


class YearlyOut(BaseModel):
    """A birthday or anniversary Oma added: shown in its own look, every year."""

    id: str
    title: str
    month: int
    day: int
    #: The year it began (born, married), when known.
    since: int | None = None
    #: Its label's sticker; None is the cake (birthday) or heart (anniversary).
    sticker: str | None = None


class DayLookOut(BaseModel):
    turn: int
    size: float
    #: 0-1 across the room left in the Day view's sticker zone; None: its usual spot.
    x: float | None = None
    y: float | None = None
    #: Month and Week: nudged from the box's corner (shares of its biggest there).
    nx: float | None = None
    ny: float | None = None


class DayStickerOut(BaseModel):
    """A sticker on a calendar day (Oma's own, never in Google)."""

    id: str
    #: None: every year on that month and day.
    year: int | None
    month: int
    day: int
    kind: str
    #: "month": on ``day`` of every month from ``year``/``month`` (the last day in
    #: shorter months); "year": every year; None: that one date.
    repeat: Literal["month", "year"] | None = None
    #: Days a repeating one was taken off just for that day.
    skips: list[date] = []
    #: How it sits on a day: turned (degrees), sized (share of the biggest that
    #: fits the Day view's sticker zone) and placed, by date.
    looks: dict[date, DayLookOut] = {}
    #: A repeating one's look on every day not in ``looks``.
    every_look: DayLookOut | None = None


class DayLookIn(BaseModel):
    day: date
    #: Left out only with ``every`` (a move alone).
    turn: int | None = Field(default=None, ge=-180, le=180)
    size: float | None = Field(default=None, ge=0.3, le=1.0)
    x: float | None = Field(default=None, ge=0, le=1)
    y: float | None = Field(default=None, ge=0, le=1)
    nx: float | None = Field(default=None, ge=-0.5, le=0.5)
    ny: float | None = Field(default=None, ge=-0.5, le=0.5)
    #: A repeating one: what's given goes on all its days.
    every: bool = False


def _day_sticker_out(d: DaySticker) -> DayStickerOut:
    repeat = "month" if d.repeat == "month" else "year" if d.year is None else None
    return DayStickerOut(
        id=str(d.id), year=d.year, month=d.month, day=d.day, kind=d.kind, repeat=repeat,
        skips=list(d.skips),
        looks={
            k.day: DayLookOut(turn=k.turn, size=k.size, x=k.x, y=k.y, nx=k.nx, ny=k.ny)
            for k in d.looks
        },
        every_look=DayLookOut.model_validate(d.every_look) if d.every_look else None,
    )  # fmt: skip


class DayStickerIn(BaseModel):
    day: date
    kind: str = Field(min_length=1, max_length=40)
    every_year: bool = False
    every_month: bool = False


class YearlyStickerIn(BaseModel):
    #: None puts the cake or heart back.
    kind: str | None = Field(default=None, max_length=40)


class DisplayOut(BaseModel):
    cards: list[CardOut] = []
    #: Recently removed cards, newest first (stickers are in ``layout.removed``).
    removed_cards: list[RemovedCardOut] = []
    #: Birthdays and anniversaries (not private ones); their Google events
    #: are left out of ``events``.
    yearly: list[YearlyOut] = []
    #: Stickers on calendar days, at most two a day.
    day_stickers: list[DayStickerOut] = []
    #: Stickers texted in, kept in the tray's Ours tab (newest first).
    my_stickers: list[MyStickerOut] = []
    #: Ours' category tabs in order (Other always among them).
    sticker_categories: list[str] = []
    time_zone: str
    members: list[MemberOut]
    events: list[EventOut]
    rings: list[RingOut]
    chores: list[ChoreOut]
    routines: list[RoutineOut] = []
    synced_at: datetime | None
    stale: bool
    needs_reconnect: bool
    weather: WeatherOut | None = None
    tags: list[TagOut] = []
    #: This screen's own settings.
    screen: ScreenValues = ScreenValues()
    #: Where cork-board items were moved to, shared by every screen.
    layout: BoardLayout = BoardLayout(order=[], stickers={})
    #: Kitchen timers counting down or ringing, soonest first.
    timers: list[TimerOut] = []
    #: Who a timer can be for, when timer texts are on; empty when off.
    timer_people: list[TimerPersonOut] = []
    #: The shared grocery list: open lines, then today's checked ones.
    groceries: list[GroceryOut] = []
    #: Cam's flight today, if one was set.
    flight: FlightOut | None = None
    #: This morning's summary, from 7 AM until noon.
    morning: str | None = None
    #: Today's dinner vote, or what's for dinner once decided.
    dinner: DinnerOut | None = None
    #: House jobs for Due soon: this week's, then safety and watch-list ones due.
    house: list[HouseRowOut] = []


def create_household_display_router(
    links: HouseholdDisplayLinks,
    calendar: HouseholdCalendar,
    chores: HouseholdChores,
    *,
    weather: HouseholdWeather | None = None,
    routines: HouseholdChoreRules | None = None,
    morning: HouseholdMorning | None = None,
    dinner: HouseholdDinner | None = None,
    path: str = "/v1/household/display",
    pair_misses_per_minute: int = 10,
    adds_per_hour: int = 30,
    display_events: HouseholdDisplayEvents | None = None,
    events_per_hour: int = 10,
    pictures: HouseholdPictures | None = None,
    screen: HouseholdScreen | None = None,
    timers: HouseholdTimers | None = None,
    timer_texts: bool = False,
    groceries: HouseholdGroceries | None = None,
    flights: HouseholdFlights | None = None,
    flight_routes: HouseholdFlightRoutes | None = None,
    voice: HouseholdVoice | None = None,
    reminders: HouseholdReminders | None = None,
    day_stickers: HouseholdDayStickers | None = None,
    house: HouseholdHouse | None = None,
    pros: HouseholdHousePros | None = None,
    changes_per_hour: int = 120,
    layout_saves_per_hour: int = 1200,
    editable_members: frozenset[str] = frozenset(),
    #: Only the pilot service: its families' calendars are all Oma's own.
    writes_all: bool = False,
    monotonic: Callable[[], float] = time.monotonic,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> APIRouter:
    """The display key reads its household's screen and may cross a chore
    off or back on, add to-dos and events, and change how this screen looks
    and sounds (Settings); it can change nothing else."""

    router = APIRouter()

    async def opened(authorization: str) -> tuple[UUID, str]:
        scheme, _, token = authorization.partition(" ")
        found = await links.opened(token.strip()) if scheme.lower() == "bearer" else None
        if found is None:
            raise HTTPException(
                401,
                "This screen's link was turned off.",
                headers=_NO_STORE | {"WWW-Authenticate": "Bearer"},
            )
        return found

    async def opened_screen(authorization: str) -> tuple[UUID, str, UUID]:
        scheme, _, token = authorization.partition(" ")
        found = await links.screen(token.strip()) if scheme.lower() == "bearer" else None
        if found is None:
            raise HTTPException(
                401,
                "This screen's link was turned off.",
                headers=_NO_STORE | {"WWW-Authenticate": "Bearer"},
            )
        return found

    misses: deque[float] = deque()

    @router.post(path + "/pair", response_model=PairOut)
    async def pair(body: PairIn, response: Response) -> PairOut:
        # Codes are typed by hand, so a few misses a minute is plenty; capping
        # misses for everyone keeps guessing a live code out of reach.
        response.headers.update(_NO_STORE)
        now = monotonic()
        while misses and now - misses[0] > 60:
            misses.popleft()
        if len(misses) >= pair_misses_per_minute:
            raise HTTPException(429, "Too many tries; wait a minute.", headers=_NO_STORE)
        token = await links.redeem(body.code[:40])
        if token is None:
            misses.append(now)
            raise HTTPException(404, "That code didn't work.", headers=_NO_STORE)
        return PairOut(token=token)

    @router.get(path, response_model=DisplayOut)
    async def display(
        start: Annotated[date, Query()],
        end: Annotated[date, Query()],
        response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> DisplayOut:
        response.headers.update(_NO_STORE)
        household, _, link_id = await opened_screen(authorization)
        try:
            view = await calendar.view(household, start, end)
        except ValueError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        forecast = await weather.now(household, view.time_zone) if weather else None
        may_edit = {
            m.id for m in view.members
            if m.is_group
            or (
                may_edit_calendar(m.name, editable_members)
                and may_write_calendar(m.name, everyone=writes_all)
            )
        }  # fmt: skip

        def editable(member_id: UUID) -> bool:
            return display_events is not None and member_id in may_edit

        yearly = await reminders.yearly(household, private=True) if reminders else []
        # Their Google events (and each year's copy, "<id>_<date>") show as the yearly look instead.
        yearly_ids = tuple(GoogleVisitWriter.google_event_id(str(y.event_id)) for y in yearly)
        shown_yearly = (
            {y.event_id for y in await reminders.yearly(household)} if reminders else set()
        )
        # Only those still on Google in this range, under Google's title (edited
        # or deleted there, the screen follows).
        on_google: dict[str, str] = {}
        for e in view.events:
            if yearly_ids and e.external_id.startswith(yearly_ids):
                on_google.setdefault(e.external_id.split("_", 1)[0], e.title)
        return DisplayOut(
            yearly=[
                YearlyOut(
                    id=str(y.event_id),
                    title=on_google[google_id],
                    month=y.month,
                    day=y.day,
                    since=y.since,
                    sticker=y.sticker,
                )  # fmt: skip
                for y, google_id in zip(yearly, yearly_ids, strict=True)
                if y.event_id in shown_yearly and google_id in on_google
            ],
            day_stickers=[
                _day_sticker_out(d)
                for d in (await day_stickers.stickers(household) if day_stickers else [])
            ],
            time_zone=view.time_zone,
            members=[
                MemberOut(
                    id=str(m.id),
                    name=m.name,
                    color=m.color,
                    is_group=m.is_group,
                    own_calendar=m.own_calendar and may_write_calendar(m.name, everyone=writes_all),
                    does_chores=m.does_chores,
                )
                for m in view.members
            ],
            events=[
                EventOut(
                    id=str(e.id),
                    member_id=str(e.member_id),
                    title=e.title,
                    all_day=e.all_day,
                    start=e.start.isoformat(),
                    end=e.end.isoformat(),
                    block=e.block,
                    tag=str(e.tag) if e.tag else None,
                    location=e.location,
                    notes=e.notes,
                    editable=editable(e.member_id),
                    ref=e.external_id if editable(e.member_id) else None,
                )  # fmt: skip
                for e in view.events
                if KEPT_OFF_SCREEN not in (e.notes or "")
                and not (yearly_ids and e.external_id.startswith(yearly_ids))
            ],
            rings=[RingOut(member_id=str(r.member_id), block=r.block) for r in view.rings],
            chores=[
                ChoreOut.of(c) for c in await chores.board(household, ZoneInfo(view.time_zone))
            ],
            routines=[RoutineOut.of(c) for c in await routines.today(household)]
            if routines
            else [],
            cards=[CardOut.of(c) for c in await pictures.cards(household)] if pictures else [],
            removed_cards=[
                RemovedCardOut(**CardOut.of(c).model_dump(), down_at=at)
                for c, at in await pictures.removed(household)
            ]
            if pictures
            else [],
            my_stickers=[
                MyStickerOut(
                    id=s.id, title=s.title, width=s.width, height=s.height, category=s.category
                )
                for s in await pictures.my_stickers(household)
            ]
            if pictures
            else [],
            sticker_categories=await pictures.categories(household) if pictures else [],
            synced_at=view.synced_at,
            stale=view.stale,
            needs_reconnect=view.needs_reconnect,
            weather=(
                WeatherOut.of(forecast, ZoneInfo(view.time_zone), clock()) if forecast else None
            ),
            tags=[TagOut.of(t) for t in view.tags],
            morning=await morning.screen_summary(household) if morning else None,
            dinner=DinnerOut.of(plan)
            if dinner and (plan := await dinner.tonight(household))
            else None,
            screen=await screen.values(link_id) if screen else ScreenValues(),
            layout=await screen.layout(household) if screen else BoardLayout(order=[], stickers={}),
            timers=[TimerOut.of(t) for t in await timers.running(household)] if timers else [],
            timer_people=await timer_people(household),
            groceries=[GroceryOut.of(g) for g in await groceries.items(household)]
            if groceries
            else [],
            house=[
                HouseRowOut(key=r.key, name=r.name, due_on=r.due_on, done=r.done, line=r.line)
                for r in await house.screen_rows(
                    household, clock().astimezone(ZoneInfo(view.time_zone)).date()
                )
            ]
            if house
            else [],
            flight=FlightOut(callsign=f.callsign, day=f.day)
            if flights
            and (
                f := await flights.today(
                    household, clock().astimezone(ZoneInfo(view.time_zone)).date()
                )
            )
            else None,
        )

    adds: dict[UUID, deque[float]] = {}

    @router.post(path + "/chores", response_model=ChoreOut, status_code=201)
    async def add_todo(
        body: ChoreIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> ChoreOut:
        """The screen adds a one-time to-do to a person's sticky."""

        response.headers.update(_NO_STORE)
        household, label = await opened(authorization)
        now = monotonic()
        recent = adds.setdefault(household, deque())
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= adds_per_hour:
            raise HTTPException(429, "That's a lot of adds; try again later.", headers=_NO_STORE)
        recent.append(now)  # held before the save, so overlapping adds can't pass the cap
        # Each line typed on the screen is its own to-do.
        lines = [" ".join(line.split()) for line in body.text.splitlines()]
        lines = [line for line in lines if line] or [""]
        text = lines[0]
        today = clock().astimezone(ZoneInfo(await calendar.time_zone(household))).date()
        try:
            if body.due_on and not today - timedelta(days=1) <= body.due_on <= today + timedelta(
                days=366
            ):
                raise ValueError("Pick a due day within the next year.")
            chore_id = (
                await chores.add_lines(
                    household, lines, member_id=body.member_id, added_by=label, due_on=body.due_on
                )
            )[0]
        except ValueError as error:
            recent.remove(now)
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return ChoreOut(
            id=str(chore_id), member_id=str(body.member_id), text=text, done_at=None,
            added_here=True, due_on=body.due_on,
        )  # fmt: skip

    voice_asks: dict[UUID, deque[float]] = {}
    # /voice/say plays (stream, plus its whole-reply fallback) per household.
    voice_says: dict[UUID, deque[float]] = {}

    def metered(counts: dict[UUID, deque[float]], household: UUID, limit: int) -> None:
        now = monotonic()
        recent = counts.setdefault(household, deque())
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= limit:
            raise HTTPException(429, "That's a lot of talking; try again later.", headers=_NO_STORE)
        recent.append(now)

    # The screen's last few spoken turns, so "Did you mean Cam?" can be answered.
    voice_threads: dict[UUID, deque[tuple[float, str, str]]] = {}
    sample_audio: list[str] = []

    def speaking(household: UUID) -> HouseholdVoice:
        if voice is None:
            raise HTTPException(404, "Voice isn't set up.", headers=_NO_STORE)
        metered(voice_asks, household, ASKS_PER_HOUR)
        return voice

    async def said(talk: HouseholdVoice, text: str) -> str:
        try:
            return base64.b64encode(await talk.speech.speak(text)).decode()
        except Exception:
            logger.warning("household voice: speech failed", exc_info=True)
            return ""

    def streams(talk: HouseholdVoice, request: Request) -> bool:
        return (
            talk.stream
            and isinstance(talk.speech, StreamingSpeech)
            and request.headers.get("x-voice-stream") == "1"
        )

    async def reply_to(
        talk: HouseholdVoice, household: UUID, screen: UUID, heard: str, streaming: bool = False
    ) -> VoiceOut:
        if not heard:
            reply = "I didn't catch that. Hold the button and try again."
            return VoiceOut(heard="", reply=reply, audio=await said(talk, reply))
        now = monotonic()
        turns = voice_threads.setdefault(screen, deque(maxlen=VOICE_TURNS))
        while turns and now - turns[0][0] > VOICE_THREAD_SECONDS:
            turns.popleft()
        history = tuple((role, words) for _, role, words in turns)
        reply = await talk.answer(household, heard, f"display:{screen}", history)
        turns.extend(((now, "owner", heard), (now, "assistant", reply)))
        if streaming:
            return VoiceOut(heard=heard, reply=reply, audio="", stream=True)
        return VoiceOut(heard=heard, reply=reply, audio=await said(talk, reply))

    @router.post(path + "/voice", response_model=VoiceOut)
    async def voice_ask(
        request: Request, response: Response, authorization: Annotated[str, Header()] = "",
        content_type: Annotated[str, Header()] = "",
    ) -> VoiceOut:  # fmt: skip
        """A clip recorded while the mic button was held; Oma answers it.

        The clip stays in memory only until it is turned into text."""

        response.headers.update(_NO_STORE)
        household, _, screen = await opened_screen(authorization)
        if int(request.headers.get("content-length") or 0) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "That clip is too long.", headers=_NO_STORE)
        talk = speaking(household)
        clip = bytearray()
        async for part in request.stream():
            clip += part
            if len(clip) > MAX_AUDIO_BYTES:
                raise HTTPException(413, "That clip is too long.", headers=_NO_STORE)
        audio = bytes(clip)
        del clip
        if not audio:
            raise HTTPException(422, "No sound came through.", headers=_NO_STORE)
        try:
            heard = (
                await talk.speech.transcribe(audio, content_type.split(";")[0].strip())
            ).strip()
        except Exception as error:
            logger.warning("household voice: transcription failed", exc_info=True)
            raise HTTPException(503, "Oma couldn't hear that.", headers=_NO_STORE) from error
        finally:
            del audio
        return await reply_to(talk, household, screen, heard, streams(talk, request))

    @router.post(path + "/voice/text", response_model=VoiceOut)
    async def voice_text(
        body: VoiceText, request: Request, response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> VoiceOut:  # fmt: skip
        """The screen's YES and No buttons answer Oma's question, spoken back."""

        response.headers.update(_NO_STORE)
        household, _, screen = await opened_screen(authorization)
        talk = speaking(household)
        return await reply_to(talk, household, screen, body.text.strip(), streams(talk, request))

    @router.post(path + "/voice/say", response_model=None)
    async def voice_say(
        body: VoiceSay, authorization: Annotated[str, Header()] = ""
    ) -> VoiceOut | StreamingResponse:
        """Oma's last answer on this screen, spoken: raw PCM as it is made,
        or the whole MP3 when ``whole``. Only her own last reply, never
        other words, so it can't be used to speak anything else."""

        household, _, screen = await opened_screen(authorization)
        talk = voice
        if talk is None or not talk.stream or not isinstance(talk.speech, StreamingSpeech):
            raise HTTPException(404, "Voice isn't set up.", headers=_NO_STORE)
        metered(voice_says, household, 2 * ASKS_PER_HOUR)
        now = monotonic()
        last = next(
            (words for at, role, words in reversed(voice_threads.get(screen, ()))
             if role == "assistant" and now - at <= VOICE_THREAD_SECONDS),
            None,
        )  # fmt: skip
        if last is None:
            raise HTTPException(404, "Nothing to say.", headers=_NO_STORE)
        if body.whole:
            return VoiceOut(heard="", reply=last, audio=await said(talk, last))
        pieces = talk.speech.speak_stream(last).__aiter__()
        try:
            first = await anext(pieces)
        except Exception as error:
            logger.warning("household voice: streamed speech failed", exc_info=True)
            raise HTTPException(503, "Oma couldn't speak.", headers=_NO_STORE) from error

        async def rest() -> AsyncIterator[bytes]:
            yield first
            try:
                async for piece in pieces:
                    yield piece
            except Exception:
                logger.warning("household voice: streamed speech stopped", exc_info=True)

        return StreamingResponse(
            rest(), media_type="audio/pcm",
            headers=_NO_STORE | {"X-Sample-Rate": str(STREAM_RATE)},
        )  # fmt: skip

    @router.post(path + "/voice/sample", response_model=VoiceOut)
    async def voice_sample(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> VoiceOut:
        """ "Hear it" in Settings."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        if not sample_audio:
            audio = await said(speaking(household), SAMPLE)
            if audio:
                sample_audio.append(audio)
        return VoiceOut(heard="", reply=SAMPLE, audio=sample_audio[0] if sample_audio else "")

    grocery_adds: dict[UUID, deque[float]] = {}

    def grocery_list() -> HouseholdGroceries:
        if groceries is None:
            raise HTTPException(404, "The grocery list isn't set up.", headers=_NO_STORE)
        return groceries

    @router.post(path + "/groceries", response_model=list[GroceryOut], status_code=201)
    async def add_grocery(
        body: GroceryIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> list[GroceryOut]:
        """The screen adds a line (or "milk, eggs"); lines already on the list are skipped."""

        response.headers.update(_NO_STORE)
        household, label = await opened(authorization)
        items = grocery_list()
        now = monotonic()
        recent = grocery_adds.setdefault(household, deque())
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= adds_per_hour * 2:
            raise HTTPException(429, "That's a lot of adds; try again later.", headers=_NO_STORE)
        recent.append(now)
        try:
            added = await items.add(household, body.text.split(","), by=label)
        except GroceryError as error:
            recent.remove(now)
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return [GroceryOut.of(g) for g in added]

    @router.post(path + "/dinner/vote", response_model=DinnerOut)
    async def dinner_vote(
        body: DinnerVoteIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> DinnerOut:
        """A tap on the screen: anyone there may vote for anyone (Cameron's choice)."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        if dinner is None:
            raise HTTPException(404, "Dinner ideas aren't on yet.", headers=_NO_STORE)
        shown = await dinner.tonight(household)
        if body.round is not None and (shown is None or shown.round != body.round):
            raise HTTPException(409, "Those ideas were replaced.", headers=_NO_STORE)
        await dinner.vote(household, body.member_id, body.pick)
        plan = await dinner.tonight(household)
        if plan is None:
            raise HTTPException(404, "There's no dinner vote going.", headers=_NO_STORE)
        return DinnerOut.of(plan)

    @router.get(path + "/dinner/setup", response_model=DinnerSetupIO)
    async def dinner_setup(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> DinnerSetupIO:
        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        if dinner is None:
            raise HTTPException(404, "Dinner ideas aren't on yet.", headers=_NO_STORE)
        cooks, staples = await dinner.setup(household)
        return DinnerSetupIO(
            people=[DinnerPersonIn(member_id=p.member_id, diet=p.diet, dislikes=p.dislikes,
                                   favourites=p.favourites, minutes=p.minutes)
                    for p in await dinner.prefs(household)],
            cooks={str(day): member for day, member in cooks.items()}, staples=staples,
        )  # fmt: skip

    @router.put(path + "/dinner/setup", response_model=DinnerSetupIO)
    async def save_dinner_setup(
        body: DinnerSetupIO, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> DinnerSetupIO:
        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        settings_allowed(household)
        if dinner is None:
            raise HTTPException(404, "Dinner ideas aren't on yet.", headers=_NO_STORE)
        try:
            for person in body.people:
                prefs = Prefs(person.member_id, "", person.diet, person.dislikes,
                              person.favourites, person.minutes)  # fmt: skip
                await dinner.set_prefs(household, prefs)
            await dinner.set_setup(
                household, {int(day): member for day, member in body.cooks.items()},
                body.staples,
            )  # fmt: skip
        except ValueError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return await dinner_setup(response, authorization)

    @router.post(path + "/groceries/clear", status_code=204)
    async def clear_groceries(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> None:
        """Takes the checked lines off the list."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        await grocery_list().clear_checked(household)

    @router.post(path + "/groceries/{item_id}", response_model=GroceryOut)
    async def tick_grocery(
        item_id: UUID, body: ChoreTick, response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> GroceryOut:  # fmt: skip
        """Checks a line off, or back on."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        item = await grocery_list().tick(household, item_id, done=body.done)
        if item is None:
            raise HTTPException(404, "That's not on the list.", headers=_NO_STORE)
        return GroceryOut.of(item)

    async def local_today(household: UUID) -> date:
        return clock().astimezone(ZoneInfo(await calendar.time_zone(household))).date()

    @router.get(path + "/flight", response_model=LiveFlightOut)
    async def live_flight(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> LiveFlightOut:
        """Today's flight and where the plane is; cached a minute on the server."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        if flights is None:
            return LiveFlightOut()
        flight, where = await flights.live(household, await local_today(household))
        out = FlightOut(callsign=flight.callsign, day=flight.day) if flight else None
        if where is None:
            tried = list(searched_for(flight.callsign)) if flight else []
            return LiveFlightOut(flight=out, reachable=flights.reachable, tried=tried)
        return LiveFlightOut(
            flight=out, found=True, reachable=flights.reachable,
            airborne=where.airborne, altitude_ft=where.altitude_ft,
            speed_kt=where.speed_kt, heading=where.heading, latitude=where.latitude,
            longitude=where.longitude, seen_at=where.seen_at,
        )  # fmt: skip

    @router.get(path + "/flight/route", response_model=FlightRouteOut)
    async def flight_route(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> FlightRouteOut:
        """Route, airports and arrival; FlightAware is asked only when needed."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        if flights is None or flight_routes is None:
            return FlightRouteOut()
        flight, where = await flights.live(household, await local_today(household))
        if flight is None:
            return FlightRouteOut(status="connected", note="No flight set today.")
        view = await flight_routes.view(household, flight, where)
        return FlightRouteOut.model_validate(
            {k: v for k, v in view.__dict__.items() if k != "asked"}, from_attributes=True
        )

    @router.post(path + "/flight/next/hide", status_code=204)
    async def hide_next_leg(
        body: HideLegIn, authorization: Annotated[str, Header()] = ""
    ) -> Response:
        """Takes a "This plane next" leg off the plane panel for good."""

        household, _ = await opened(authorization)
        if flight_routes is not None:
            await flight_routes.hide(household, body.id)
        return Response(status_code=204, headers=_NO_STORE)

    flight_sets: dict[UUID, deque[float]] = {}

    @router.put(path + "/flight", response_model=FlightOut)
    async def set_flight(
        body: FlightIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> FlightOut:
        """The flight number typed on the screen; it replaces today's."""

        response.headers.update(_NO_STORE)
        household, label = await opened(authorization)
        if flights is None:
            raise HTTPException(404, "Flights aren't set up.", headers=_NO_STORE)
        now = monotonic()
        recent = flight_sets.setdefault(household, deque())
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= adds_per_hour:
            raise HTTPException(429, "That's a lot of changes; try again later.", headers=_NO_STORE)
        try:
            flight = await flights.set(
                household, body.flight, await local_today(household), by=label
            )
        except FlightError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        recent.append(now)
        return FlightOut(callsign=flight.callsign, day=flight.day)

    @router.delete(path + "/flight", status_code=204)
    async def clear_flight(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> None:
        """Takes today's flight off the screen."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        if flights is not None:
            await flights.clear(household)

    timer_starts: dict[UUID, deque[float]] = {}

    async def may_get_texts(household: UUID) -> set[UUID]:
        if reminders is None:
            return set()
        return {r.member_id for r in await reminders.recipients(household) if r.member_id}

    async def timer_people(household: UUID) -> list[TimerPersonOut]:
        if not (timer_texts and timers and reminders):
            return []
        allowed = await may_get_texts(household)
        return [
            TimerPersonOut(id=str(member), name=name, texts=member in allowed)
            for member, name in await timers.people(household)
        ]

    @router.post(path + "/timers", response_model=TimerOut, status_code=201)
    async def start_timer(
        body: TimerIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> TimerOut:
        """The screen starts a named kitchen timer; every screen counts it down."""

        response.headers.update(_NO_STORE)
        household, label = await opened(authorization)
        if timers is None:
            raise HTTPException(404, "Timers aren't set up.", headers=_NO_STORE)
        now = monotonic()
        recent = timer_starts.setdefault(household, deque())
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= adds_per_hour:
            raise HTTPException(429, "That's a lot of timers; try again later.", headers=_NO_STORE)
        recent.append(now)
        chosen: list[UUID] = []
        if body.text_to and timer_texts and reminders is not None:
            allowed = await may_get_texts(household)
            chosen = [member for member in dict.fromkeys(body.text_to) if member in allowed]
        try:
            timer = await timers.start(
                household, body.label, body.seconds, by=label, text_to=chosen
            )
        except TimerError as error:
            recent.remove(now)
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        out = TimerOut.of(timer)
        if chosen and reminders is not None:
            names = await reminders.names(household)
            out.texts = [names[member] for member in chosen if member in names]
        return out

    @router.get(path + "/timers", response_model=list[TimerOut])
    async def list_timers(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> list[TimerOut]:
        """The timers counting down or ringing, so a screen can drop one stopped by text
        within seconds instead of at its next full refresh."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        return [TimerOut.of(t) for t in await timers.running(household)] if timers else []

    @router.delete(path + "/timers/{timer_id}", status_code=204)
    async def stop_timer(
        timer_id: UUID, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> None:
        """Stops a timer, counting down or ringing; stopping it twice is fine."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        if timers is None:
            raise HTTPException(404, "Timers aren't set up.", headers=_NO_STORE)
        await timers.stop(household, timer_id)

    event_adds: dict[UUID, deque[float]] = {}

    @router.post(path + "/events", response_model=NewEventOut, status_code=201)
    async def add_event(
        body: NewEventIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> NewEventOut:
        """The screen adds a new event to a family calendar (never edits)."""

        response.headers.update(_NO_STORE)
        household, label = await opened(authorization)
        if display_events is None:
            raise HTTPException(503, "Adding events isn't set up.", headers=_NO_STORE)
        now = monotonic()
        recent = event_adds.setdefault(household, deque())
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= events_per_hour:
            raise HTTPException(429, "That's a lot of events; try again later.",
                                headers=_NO_STORE)  # fmt: skip
        recent.append(now)
        try:
            added = await display_events.add(
                household, title=body.title[:200], day=body.day, at=body.time,
                minutes=body.minutes, member_id=body.member_id, by=label,
                location=body.location, notes=body.notes,
            )  # fmt: skip
        except DisplayEventError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return NewEventOut(
            id=str(added.id), calendar=added.calendar, title=added.title, when=added.when,
            undo_until=added.undo_until,
        )  # fmt: skip

    async def may_edit(household: UUID) -> set[UUID]:
        return {
            m.id for m in await calendar.members(household)
            if m.is_group
            or (
                may_edit_calendar(m.name, editable_members)
                and may_write_calendar(m.name, everyone=writes_all)
            )
        }  # fmt: skip

    async def editing(authorization: str, member_id: UUID) -> tuple[UUID, str]:
        household, label = await opened(authorization)
        if display_events is None:
            raise HTTPException(503, "Changing events isn't set up.", headers=_NO_STORE)
        if member_id not in await may_edit(household):
            raise HTTPException(403, "This screen can't change that calendar.", headers=_NO_STORE)
        now = monotonic()
        recent = event_adds.setdefault(household, deque())
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= events_per_hour:
            raise HTTPException(429, "That's a lot of changes; try again later.",
                                headers=_NO_STORE)  # fmt: skip
        recent.append(now)
        return household, label

    @router.post(path + "/events/edit", response_model=EventEditOut)
    async def edit_event(
        body: EventEditIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> EventEditOut:
        """The screen changes an event on the Family or an allowed calendar, in Google."""

        response.headers.update(_NO_STORE)
        household, label = await editing(authorization, body.member_id)
        assert display_events is not None
        try:
            when = await display_events.change(
                household, member_id=body.member_id, ref=body.ref[:1024],
                title=body.title[:200], day=body.day, at=body.time, minutes=body.minutes,
                location=body.location, notes=body.notes, by=label,
            )  # fmt: skip
        except DisplayEventError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return EventEditOut(when=when)

    @router.post(path + "/events/delete", status_code=204)
    async def delete_event(
        body: EventRefIn, authorization: Annotated[str, Header()] = ""
    ) -> Response:
        """The screen deletes an event on the Family or an allowed calendar, in
        Google (its trash keeps it 30 days). The screen asks first; no undo."""

        household, label = await editing(authorization, body.member_id)
        assert display_events is not None
        try:
            await display_events.remove(
                household, member_id=body.member_id, ref=body.ref[:1024], by=label
            )
        except DisplayEventError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return Response(status_code=204, headers=_NO_STORE)

    @router.post(path + "/events/clear-status", response_model=StatusClearOut)
    async def clear_status(
        body: StatusClearIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> StatusClearOut:
        """The screen takes a status off the Family or an allowed calendar in
        Google: the whole range, or one day. The screen asks first."""

        response.headers.update(_NO_STORE)
        household, label = await editing(authorization, body.member_id)
        assert display_events is not None
        try:
            token, title = await display_events.clear_status(
                household, member_id=body.member_id, ref=body.ref[:1024], day=body.day, by=label
            )
        except DisplayEventError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return StatusClearOut(undo=token, title=title)

    @router.post(path + "/events/clear-status/{token}/undo", status_code=204)
    async def undo_clear_status(
        token: UUID, authorization: Annotated[str, Header()] = ""
    ) -> Response:
        household, label = await opened(authorization)
        if display_events is None:
            raise HTTPException(503, "Changing events isn't set up.", headers=_NO_STORE)
        try:
            done = await display_events.undo_clear(household, token, by=label)
        except DisplayEventError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        if not done:
            raise HTTPException(404, "It's too late to undo that.", headers=_NO_STORE)
        return Response(status_code=204, headers=_NO_STORE)

    @router.post(path + "/events/{event_id}/undo", status_code=204)
    async def undo_event(
        event_id: UUID, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> Response:
        household, label = await opened(authorization)
        if display_events is None:
            raise HTTPException(503, "Adding events isn't set up.", headers=_NO_STORE)
        try:
            undone = await display_events.undo(household, event_id, by=label)
        except DisplayEventError as error:
            raise HTTPException(502, str(error), headers=_NO_STORE) from error
        if not undone:
            raise HTTPException(404, "That can't be undone any more.", headers=_NO_STORE)
        return Response(status_code=204, headers=_NO_STORE)

    def _pictures() -> HouseholdPictures:
        if pictures is None:
            raise HTTPException(503, "Pictures aren't set up.", headers=_NO_STORE)
        return pictures

    @router.get(path + "/pictures/{picture_id}/{size}")
    async def picture(
        picture_id: UUID, size: str, authorization: Annotated[str, Header()] = ""
    ) -> Response:
        household, _ = await opened(authorization)
        try:
            content = await _pictures().image(household, picture_id, size)
        except PictureError as error:
            raise HTTPException(404, str(error), headers=_NO_STORE) from error
        return Response(
            content,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=600", "X-Robots-Tag": "noindex"},
        )

    @router.get(path + "/stickers/{sticker_id}")
    async def my_sticker(
        sticker_id: UUID,
        size: Annotated[str, Query(pattern="^(full|board|thumb)$")] = "full",
        authorization: Annotated[str, Header()] = "",
    ) -> Response:
        household, _ = await opened(authorization)
        try:
            content = await _pictures().sticker_image(household, sticker_id, size)
        except PictureError as error:
            raise HTTPException(404, str(error), headers=_NO_STORE) from error
        return Response(
            content,
            media_type="image/png" if size == "full" else "image/webp",
            # A sticker's picture never changes, so the iPad keeps it a day.
            headers={"Cache-Control": "private, max-age=86400", "X-Robots-Tag": "noindex"},
        )

    @router.delete(path + "/stickers/{sticker_id}", status_code=204)
    async def remove_my_sticker(
        sticker_id: UUID, authorization: Annotated[str, Header()] = ""
    ) -> Response:
        household, _ = await opened(authorization)
        try:
            await _pictures().remove_sticker(household, sticker_id)
        except PictureError as error:
            raise HTTPException(404, str(error), headers=_NO_STORE) from error
        return Response(status_code=204, headers=_NO_STORE)

    @router.put(path + "/stickers/{sticker_id}/category", status_code=204)
    async def my_sticker_category(
        sticker_id: UUID, body: StickerCategoryIn, authorization: Annotated[str, Header()] = ""
    ) -> Response:
        """Moves an Ours sticker to another tab (a new name adds that tab)."""

        household, _ = await opened(authorization)
        try:
            await _pictures().set_category(household, sticker_id, body.category)
        except PictureError as error:
            raise HTTPException(400, str(error), headers=_NO_STORE) from error
        return Response(status_code=204, headers=_NO_STORE)

    @router.put(path + "/sticker-categories", response_model=list[str])
    async def sticker_categories(
        body: StickerCategoriesIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> list[str]:
        """Adds, renames or drops one of Ours' tabs (a dropped tab's stickers
        go to Other); returns the tabs as they are now."""

        response.headers.update(_NO_STORE)
        household, _ = await opened(authorization)
        pictures = _pictures()
        try:
            if body.action == "add":
                await pictures.add_category(household, body.category)
            elif body.action == "rename":
                await pictures.rename_category(household, body.category, body.new_name)
            else:
                await pictures.drop_category(household, body.category)
        except PictureError as error:
            raise HTTPException(400, str(error), headers=_NO_STORE) from error
        return await pictures.categories(household)

    @router.post(path + "/pictures/{picture_id}/{action}", response_model=CardOut)
    async def card_action(
        picture_id: UUID,
        action: str,
        response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> CardOut:
        response.headers.update(_NO_STORE)
        household, label = await opened(authorization)
        service = _pictures()
        try:
            if action == "pin":
                card = await service.pin(household, picture_id)
            elif action == "unpin":
                card = await service.unpin(household, picture_id)
            elif action == "shelve":
                card = await service.shelve(household, picture_id)
            elif action == "board":
                card = await service.to_board(household, picture_id)
            elif action == "delete":
                card = await service.delete(household, picture_id, by=label)
            elif action == "undelete":
                card = await service.undelete(household, picture_id)
            else:
                raise HTTPException(404, "Not found.", headers=_NO_STORE)
        except PictureError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return CardOut.of(card)

    @router.delete(path + "/chores/{chore_id}", status_code=204)
    async def remove_todo(
        chore_id: UUID,
        response: Response,
        authorization: Annotated[str, Header()] = "",
        edited: bool = False,
    ) -> Response:
        """Deletes a to-do this screen added; with edited=true (the sticky's
        edit mode, after a Yes) any line."""

        household, label = await opened(authorization)
        if edited:
            if not await chores.take_off(household, chore_id, by=label):
                raise HTTPException(404, "That line isn't on the board.", headers=_NO_STORE)
            return Response(status_code=204, headers=_NO_STORE)
        if not await chores.remove_added(household, chore_id, by=label):
            raise HTTPException(404, "Only to-dos added here can be deleted here.",
                                headers=_NO_STORE)  # fmt: skip
        return Response(status_code=204, headers=_NO_STORE)

    @router.patch(path + "/chores/{chore_id}", response_model=ChoreOut)
    async def rename_todo(
        chore_id: UUID,
        body: ChoreEdit,
        response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> ChoreOut:
        """The sticky's edit mode rewrites a line."""

        response.headers.update(_NO_STORE)
        household, label = await opened(authorization)
        try:
            chore = await chores.rename(household, chore_id, body.text, by=label)
        except ValueError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        if chore is None:
            raise HTTPException(404, "That line isn't on the board.", headers=_NO_STORE)
        return ChoreOut.of(chore)

    @router.post(path + "/chores/{chore_id}", response_model=ChoreOut)
    async def tick(
        chore_id: UUID,
        body: ChoreTick,
        response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> ChoreOut:
        response.headers.update(_NO_STORE)
        household, label = await opened(authorization)
        chore = await chores.mark(household, chore_id, done=body.done, by=label)
        if chore is None:
            raise HTTPException(404, "That chore isn't on the board.", headers=_NO_STORE)
        return ChoreOut.of(chore)

    @router.post(path + "/routines/{chore_day_id}", response_model=RoutineOut)
    async def tick_routine(
        chore_day_id: UUID,
        body: ChoreTick,
        response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> RoutineOut:
        response.headers.update(_NO_STORE)
        household, label = await opened(authorization)
        chore = (
            await routines.mark(household, chore_day_id, done=body.done, by=label)
            if routines
            else None
        )
        if chore is None:
            raise HTTPException(404, "That chore isn't on today's list.", headers=_NO_STORE)
        return RoutineOut.of(chore)

    changes: deque[tuple[UUID, float]] = deque()

    def settings_allowed(household: UUID) -> HouseholdScreen:
        if screen is None:
            raise HTTPException(404, "Settings aren't on yet.", headers=_NO_STORE)
        now = monotonic()
        while changes and now - changes[0][1] > 3600:
            changes.popleft()
        if sum(1 for owner, _ in changes if owner == household) >= changes_per_hour:
            raise HTTPException(429, "Too many changes; try again later.", headers=_NO_STORE)
        changes.append((household, now))
        return screen

    layout_saves: deque[tuple[UUID, float]] = deque()

    def layout_allowed(household: UUID) -> HouseholdScreen:
        """Every move, turn and take-down saves the board, so it has its own
        allowance: a busy hour of tidying must never use up Settings' (or be refused)."""
        if screen is None:
            raise HTTPException(404, "Settings aren't on yet.", headers=_NO_STORE)
        now = monotonic()
        while layout_saves and now - layout_saves[0][1] > 3600:
            layout_saves.popleft()
        if sum(1 for owner, _ in layout_saves if owner == household) >= layout_saves_per_hour:
            raise HTTPException(429, "Too many changes; try again later.", headers=_NO_STORE)
        layout_saves.append((household, now))
        return screen

    async def settings_out(household: UUID, link_id: UUID) -> SettingsOut:
        if screen is None:
            raise HTTPException(404, "Settings aren't on yet.", headers=_NO_STORE)
        members = await calendar.members(household)
        return SettingsOut(
            values=await screen.values(link_id),
            tags=[TagOut.of(t) for t in await screen.tags(household)],
            members=[
                MemberOut(
                    id=str(m.id),
                    name=m.name,
                    color=m.color,
                    is_group=m.is_group,
                    own_calendar=m.own_calendar and may_write_calendar(m.name, everyone=writes_all),
                    does_chores=m.does_chores,
                )
                for m in members
            ],  # fmt: skip
            palette=PALETTE,
            changes=[
                ChangeOut(at=at, by=by, what=what)
                for at, by, what in await screen.changes(household, 20)
            ],  # fmt: skip
            ask_yes=await reminders.asks_yes(household) if reminders else False,
            morning_texts=await reminders.morning_texts(household) if reminders else True,
        )

    def refused(error: ScreenError) -> HTTPException:
        return HTTPException(422, str(error), headers=_NO_STORE)

    @router.get(path + "/settings", response_model=SettingsOut)
    async def settings(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> SettingsOut:
        response.headers.update(_NO_STORE)
        household, _, link_id = await opened_screen(authorization)
        return await settings_out(household, link_id)

    @router.put(path + "/settings", response_model=SettingsOut)
    async def save_settings(
        body: ScreenValues, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> SettingsOut:
        response.headers.update(_NO_STORE)
        household, label, link_id = await opened_screen(authorization)
        await settings_allowed(household).save_values(household, link_id, body, by=label)
        return await settings_out(household, link_id)

    @router.put(path + "/settings/ask-yes", response_model=SettingsOut)
    async def save_ask_yes(
        body: AskYesIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> SettingsOut:
        response.headers.update(_NO_STORE)
        household, _, link_id = await opened_screen(authorization)
        settings_allowed(household)
        if reminders is None:
            raise HTTPException(404, "Settings aren't on yet.", headers=_NO_STORE)
        await reminders.set_ask_yes(household, on=body.on)
        return await settings_out(household, link_id)

    @router.put(path + "/settings/morning-texts", response_model=SettingsOut)
    async def save_morning_texts(
        body: AskYesIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> SettingsOut:
        response.headers.update(_NO_STORE)
        household, _, link_id = await opened_screen(authorization)
        settings_allowed(household)
        if reminders is None:
            raise HTTPException(404, "Settings aren't on yet.", headers=_NO_STORE)
        await reminders.set_morning_texts(household, on=body.on)
        return await settings_out(household, link_id)

    async def house_out(household: UUID) -> HouseOut:
        if house is None:
            raise HTTPException(404, "House jobs aren't on yet.", headers=_NO_STORE)
        zone = await reminders.zone(household) if reminders else ZoneInfo("America/Los_Angeles")
        settings = await house.settings(household)
        profile = await house.profile(household)
        kept = await house.house_list(household)
        return HouseOut(
            on=settings.on, day=settings.day, days=list(DAYS), caveat=CAVEAT,
            old_house=kept.old_house, groups=dict(kept.groups), rough=kept.rough,
            jobs=[HouseJobOut.of(j, profile)
                  for j in await house.jobs(household, clock().astimezone(zone).date())],
            profile=HouseProfileIO.of(profile), can_find_pros=pros is not None and pros.ready,
            pros={k: ProsOut.of(v) for k, v in (await pros.kept(household, profile.near)).items()}
            if pros else {},
        )  # fmt: skip

    @router.get(path + "/house", response_model=HouseOut)
    async def house_jobs(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> HouseOut:
        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        return await house_out(household)

    @router.put(path + "/house", response_model=HouseOut)
    async def save_house(
        body: HouseSettingsIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> HouseOut:
        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        settings_allowed(household)
        if house is None:
            raise HTTPException(404, "House jobs aren't on yet.", headers=_NO_STORE)
        await house.set_settings(household, on=body.on, day=body.day)
        return await house_out(household)

    @router.put(path + "/house/profile", response_model=HouseOut)
    async def save_house_profile(
        body: HouseProfileIO, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> HouseOut:
        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        settings_allowed(household)
        if house is None:
            raise HTTPException(404, "House jobs aren't on yet.", headers=_NO_STORE)
        fields = body.model_dump(exclude={"saved"})
        fields["appliances"] = [a for a in (" ".join(x.split())[:40] for x in body.appliances) if a]
        try:
            await house.set_profile(household, **fields)
        except HouseError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return await house_out(household)

    @router.post(path + "/house/{key}/pros", response_model=HouseOut)
    async def find_house_pros(
        key: str,
        response: Response,
        again: bool = False,
        authorization: Annotated[str, Header()] = "",
    ) -> HouseOut:
        """A read-only lookup of local licensed pros; nobody is contacted."""

        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        settings_allowed(household)
        if house is None or pros is None:
            raise HTTPException(404, "Looking up pros isn't on yet.", headers=_NO_STORE)
        try:
            await pros.find(household, key, await house.profile(household), again=again)
        except HouseError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        except ProLookupError as error:
            raise HTTPException(503, str(error), headers=_NO_STORE) from error
        return await house_out(household)

    @router.put(path + "/house/{key}", response_model=HouseOut)
    async def save_house_job(
        key: str,
        body: HouseJobIn,
        response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> HouseOut:
        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        settings_allowed(household)
        if house is None:
            raise HTTPException(404, "House jobs aren't on yet.", headers=_NO_STORE)
        try:
            await house.edit(
                household, key, on=body.on, every=body.every_months,
                last_done=body.last_done, clear_done=body.clear_done, fixed=body.fixed,
            )  # fmt: skip
        except HouseError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return await house_out(household)

    @router.post(path + "/house/{key}/done", response_model=HouseRowOut)
    async def tick_house_job(
        key: str,
        body: HouseTickIn,
        response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> HouseRowOut:
        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        if house is None:
            raise HTTPException(404, "House jobs aren't on yet.", headers=_NO_STORE)
        try:
            job = await house.tick(household, key, done=body.done)
        except HouseError as error:
            raise HTTPException(404, str(error), headers=_NO_STORE) from error
        today = await house.today(household)
        return HouseRowOut(
            key=job.key, name=job.name, due_on=job.due_on or today, done=job.last_done == today
        )

    @router.put(path + "/board/layout", response_model=BoardLayout)
    async def save_layout(
        body: BoardLayout, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> BoardLayout:
        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        try:
            return await layout_allowed(household).save_layout(household, body)
        except ScreenError as error:
            raise refused(error) from error

    @router.delete(path + "/board/stickers/{key}", status_code=204)
    async def take_down_sticker(
        key: Annotated[str, Path(pattern=r"^k-[A-Za-z0-9-]{1,40}$")],
        authorization: Annotated[str, Header()] = "",
    ) -> Response:
        """One sticker off the Pinboard, the rest of the board untouched (a take-down
        the screen couldn't save with the whole board); already down is fine. It
        doesn't count toward the board's allowance, so a refused save can still be
        taken down this way."""
        household, _, _ = await opened_screen(authorization)
        if screen is None:
            raise HTTPException(404, "Settings aren't on yet.", headers=_NO_STORE)
        await screen.remove_sticker(household, key, keep=True)
        return Response(status_code=204, headers=_NO_STORE)

    @router.post(path + "/board/stickers/{key}/back", status_code=204)
    async def put_back_sticker(
        key: Annotated[str, Path(pattern=r"^k-[A-Za-z0-9-]{1,40}$")],
        authorization: Annotated[str, Header()] = "",
    ) -> Response:
        """A sticker from Recently removed goes back on the Pinboard where it was."""
        household, _, _ = await opened_screen(authorization)
        if screen is None:
            raise HTTPException(404, "Settings aren't on yet.", headers=_NO_STORE)
        try:
            back = await screen.put_back_sticker(household, key)
        except ScreenError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        if not back:
            raise HTTPException(404, "That sticker isn't in Recently removed.",
                                headers=_NO_STORE)  # fmt: skip
        return Response(status_code=204, headers=_NO_STORE)

    @router.delete(path + "/board/removed", status_code=204)
    async def empty_removed(authorization: Annotated[str, Header()] = "") -> Response:
        """Empties Recently removed: its stickers and cards are gone for good."""
        household, _, _ = await opened_screen(authorization)
        if screen is not None:
            await screen.empty_removed(household)
        if pictures is not None:
            await pictures.empty_removed(household)
        return Response(status_code=204, headers=_NO_STORE)

    def day_stickers_on(household: UUID) -> HouseholdDayStickers:
        """Putting stickers on days and taking them off shares the board's allowance."""
        layout_allowed(household)
        if day_stickers is None:
            raise HTTPException(404, "Day stickers aren't on yet.", headers=_NO_STORE)
        return day_stickers

    @router.post(path + "/day-stickers", response_model=DayStickerOut, status_code=201)
    async def put_day_sticker(
        body: DayStickerIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> DayStickerOut:
        response.headers.update(_NO_STORE)
        household, _, _ = await opened_screen(authorization)
        try:
            days = day_stickers_on(household)
            made = await days.add(
                household, body.day, body.kind, every_year=body.every_year,
                every_month=body.every_month,
            )  # fmt: skip
        except DayStickerError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        return next(_day_sticker_out(d) for d in await days.stickers(household) if d.id == made)

    @router.delete(path + "/day-stickers/{sticker_id}", status_code=204)
    async def take_down_day_sticker(
        sticker_id: UUID,
        authorization: Annotated[str, Header()] = "",
        only: Annotated[date | None, Query()] = None,
    ) -> Response:
        """Off its day (every time, for one that repeats, unless ``only`` names
        the one day); already off is fine."""
        household, _, _ = await opened_screen(authorization)
        days = day_stickers_on(household)
        if only is None:
            await days.remove(household, sticker_id)
        else:
            await days.skip(household, sticker_id, only)
        return Response(status_code=204, headers=_NO_STORE)

    @router.put(path + "/day-stickers/{sticker_id}/look", status_code=204)
    async def day_sticker_look(
        sticker_id: UUID, body: DayLookIn, authorization: Annotated[str, Header()] = ""
    ) -> Response:
        """Turns and sizes a sticker on one of its days (that day only, or with
        ``every`` all a repeating one's days)."""

        household, _, _ = await opened_screen(authorization)
        try:
            kept = await day_stickers_on(household).set_look(
                household, sticker_id, body.day, turn=body.turn, size=body.size,
                x=body.x, y=body.y, nx=body.nx, ny=body.ny, every=body.every,
            )  # fmt: skip
        except DayStickerError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error
        if not kept:
            raise HTTPException(404, "That sticker is gone.", headers=_NO_STORE)
        return Response(status_code=204, headers=_NO_STORE)

    @router.put(path + "/yearly/{event_id}/sticker", status_code=204)
    async def yearly_sticker(
        event_id: UUID, body: YearlyStickerIn, authorization: Annotated[str, Header()] = ""
    ) -> Response:
        household, _, _ = await opened_screen(authorization)
        try:
            await day_stickers_on(household).set_yearly(household, event_id, body.kind)
        except DayStickerError as error:
            raise HTTPException(404, str(error), headers=_NO_STORE) from error
        return Response(status_code=204, headers=_NO_STORE)

    @router.post(path + "/settings/tags", response_model=SettingsOut, status_code=201)
    async def add_tag(
        body: TagIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> SettingsOut:
        response.headers.update(_NO_STORE)
        household, label, link_id = await opened_screen(authorization)
        try:
            await settings_allowed(household).add_tag(
                household, name=body.name, trigger=body.trigger, member_id=body.member_id,
                color=body.color, away=body.away, link_id=link_id, by=label,
                enabled=body.enabled,
            )  # fmt: skip
        except ScreenError as error:
            raise refused(error) from error
        return await settings_out(household, link_id)

    @router.put(path + "/settings/tags/{tag_id}", response_model=SettingsOut)
    async def edit_tag(
        tag_id: UUID, body: TagIn, response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> SettingsOut:  # fmt: skip
        response.headers.update(_NO_STORE)
        household, label, link_id = await opened_screen(authorization)
        try:
            await settings_allowed(household).edit_tag(
                household, tag_id, name=body.name, trigger=body.trigger,
                member_id=body.member_id, color=body.color, enabled=body.enabled,
                away=body.away, link_id=link_id, by=label,
            )  # fmt: skip
        except ScreenError as error:
            raise refused(error) from error
        return await settings_out(household, link_id)

    @router.delete(path + "/settings/tags/{tag_id}", response_model=SettingsOut)
    async def delete_tag(
        tag_id: UUID, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> SettingsOut:
        response.headers.update(_NO_STORE)
        household, label, link_id = await opened_screen(authorization)
        try:
            await settings_allowed(household).delete_tag(
                household, tag_id, link_id=link_id, by=label
            )
        except ScreenError as error:
            raise refused(error) from error
        return await settings_out(household, link_id)

    @router.put(path + "/settings/colors/{member_id}", response_model=SettingsOut)
    async def set_color(
        member_id: UUID, body: ColorIn, response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> SettingsOut:  # fmt: skip
        response.headers.update(_NO_STORE)
        household, label, link_id = await opened_screen(authorization)
        try:
            await settings_allowed(household).set_color(
                household, member_id, body.color, link_id=link_id, by=label
            )
        except ScreenError as error:
            raise refused(error) from error
        return await settings_out(household, link_id)

    return router


_PAGE = (
    "<!doctype html><meta charset=utf-8><meta name=robots content=noindex>"
    "<meta name=viewport content='width=device-width'>"
    "<title>Counter calendar</title>"
    "<body style='font:18px system-ui;max-width:32em;margin:3em auto;padding:0 1em'>"
    "<h1>{title}</h1><p>{body}</p></body>"
)


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        _PAGE.format(title=escape(title), body=escape(body)),
        status_code=status,
        headers=_NO_STORE,
    )


def create_household_google_router(
    connect: HouseholdGoogleConnect, *, path: str = "/v1/household/google/callback"
) -> APIRouter:
    router = APIRouter()

    @router.get(path)
    async def google_callback(code: str = "", state: str = "", error: str = "") -> HTMLResponse:
        if error or not code or not state:
            return _page("Not connected", "Google sign-in was cancelled. Nothing changed.", 400)
        try:
            result = await connect.finish(code=code, state=state)
        except CalendarConnectError as refused:
            return _page("Not connected", str(refused), 400)
        if not result.found:
            return _page(
                "Not connected",
                "None of the calendars were found. Name them exactly: "
                + ", ".join(result.missing)
                + ".",
                400,
            )
        body = "Connected: " + ", ".join(result.found) + "."
        if result.missing:
            body += " Not found (name these exactly): " + ", ".join(result.missing) + "."
        body += ' Titles that make rings: "Vacation: Tahoe", "Working".'
        return _page("Counter calendar connected", body + " You can close this page.")

    return router


class ApprovalPairIn(BaseModel):
    code: str


class PushKeysIn(BaseModel):
    p256dh: str
    auth: str


class SubscriptionIn(BaseModel):
    endpoint: str | None = None
    keys: PushKeysIn | None = None


class PendingOut(BaseModel):
    id: str
    what: str
    source: str
    choices: list[int]
    expires_at: datetime


class ApprovalsOut(BaseModel):
    #: The phone's name ("Cam's iPhone").
    label: str
    can_push: bool
    push_key: str | None
    requests: list[PendingOut]


class PickIn(BaseModel):
    #: The number tapped; null for Deny.
    pick: int | None = None


class OutcomeOut(BaseModel):
    outcome: str


def create_household_approval_router(
    approvals: HouseholdApprovals,
    *,
    push_key: str | None = None,
    path: str = "/v1/household/approve",
    pair_misses_per_minute: int = 10,
    monotonic: Callable[[], float] = time.monotonic,
) -> APIRouter:
    """A member's paired phone (its key in the Authorization header) sees and
    answers only that member's private requests."""

    router = APIRouter()

    async def opened(authorization: str) -> Device:
        scheme, _, token = authorization.partition(" ")
        found = await approvals.device(token.strip()) if scheme.lower() == "bearer" else None
        if found is None:
            raise HTTPException(
                401, "This phone was turned off.",
                headers=_NO_STORE | {"WWW-Authenticate": "Bearer"},
            )  # fmt: skip
        return found

    misses: deque[float] = deque()

    @router.post(path + "/pair", response_model=PairOut)
    async def pair(body: ApprovalPairIn, response: Response) -> PairOut:
        response.headers.update(_NO_STORE)
        now = monotonic()
        while misses and now - misses[0] > 60:
            misses.popleft()
        if len(misses) >= pair_misses_per_minute:
            raise HTTPException(429, "Too many tries; wait a minute.", headers=_NO_STORE)
        token = await approvals.redeem(body.code[:40])
        if token is None:
            misses.append(now)
            raise HTTPException(404, "That code didn't work.", headers=_NO_STORE)
        return PairOut(token=token)

    @router.get(path, response_model=ApprovalsOut)
    async def waiting(
        response: Response, authorization: Annotated[str, Header()] = ""
    ) -> ApprovalsOut:
        response.headers.update(_NO_STORE)
        device = await opened(authorization)
        return ApprovalsOut(
            label=device.label,
            can_push=device.can_push,
            push_key=push_key,
            requests=[
                PendingOut(
                    id=str(p.id),
                    what=p.what,
                    source=p.source,
                    choices=list(p.choices),
                    expires_at=p.expires_at,
                )  # fmt: skip
                for p in await approvals.pending(device)
            ],
        )

    @router.post(path + "/subscription", status_code=204)
    async def subscription(
        body: SubscriptionIn, response: Response, authorization: Annotated[str, Header()] = ""
    ) -> None:
        response.headers.update(_NO_STORE)
        device = await opened(authorization)
        subscribed = (
            PushSubscription(body.endpoint[:1000], body.keys.p256dh[:200], body.keys.auth[:100])
            if body.endpoint and body.keys
            else None
        )
        try:
            await approvals.subscribe(device, subscribed)
        except ApprovalError as error:
            raise HTTPException(422, str(error), headers=_NO_STORE) from error

    @router.post(path + "/{approval_id}", response_model=OutcomeOut)
    async def decide(
        approval_id: UUID,
        body: PickIn,
        response: Response,
        authorization: Annotated[str, Header()] = "",
    ) -> OutcomeOut:
        response.headers.update(_NO_STORE)
        device = await opened(authorization)
        try:
            return OutcomeOut(outcome=await approvals.decide(device, approval_id, body.pick))
        except ApprovalError as error:
            raise HTTPException(404, str(error), headers=_NO_STORE) from error

    return router
