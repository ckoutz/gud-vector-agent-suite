"""Local licensed pros for a house job: a read-only web lookup of public
directories and license pages near home, kept 90 days per trade.

Oma only lists names for Cam to check. She never contacts, books or pays
anyone; a request to a business is a draft he sends himself."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.house import HouseError, HouseholdHouse, HouseProfile
from gvas.scheduling.household.house_details import (
    DIY,
    LEAD_BEFORE,
    PRO,
    TRADES,
    Trade,
    detail,
    lead_flag,
)
from gvas.scheduling.household.house_jobs import Detail, HouseItem
from gvas.scheduling.household.records import HouseholdHouseProsRecord
from gvas.scheduling.household.reminders import HouseholdReminders

KEEP = timedelta(days=90)
#: A fresh lookup for a trade looked up less than this ago returns the kept one.
AGAIN = timedelta(days=1)
MOST = 3
RELIABILITY = (
    "Names to check, not recommendations: from a web search of public listings. I couldn't "
    "confirm a license is active, insurance, or reviews."
)
ASK = ("their CSLB license number and that it's active", "proof of liability insurance "
       "(and workers' comp if they have staff)", "a written, itemized quote")  # fmt: skip
_LICENSE = re.compile(r"\b\d{5,8}\b")
_URL = re.compile(r"https?://[^\s()\[\]<>\"']+")
#: Search citations the model adds: "([site.com](https://...))" or "[text](url)".
_CITED = re.compile(r"\s*\(\[[^\]]*\]\([^)]*\)\)")
_LINKED = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def _site(text: str) -> str:
    found = _URL.search(text)
    if not found:
        return ""
    url = re.sub(r"[?&]utm_[^&#]*", "", found.group(0)).rstrip(".,;")
    return url[:200]


def _plain(text: str, size: int) -> str:
    return " ".join(_LINKED.sub(r"\1", _CITED.sub("", text)).split())[:size]


class ProLookupError(ValueError):
    """The lookup couldn't run (no key, the search failed)."""


@dataclass(frozen=True)
class Pro:
    name: str
    website: str = ""
    phone: str = ""
    license: str = ""
    #: Why it's listed, in a few words ("C-20 license shown; based in Springfield").
    why: str = ""


@dataclass(frozen=True)
class ProList:
    trade: Trade
    near: str
    found_on: date
    pros: tuple[Pro, ...]


class FindPros(Protocol):
    async def __call__(self, trade: Trade, near: str, city: str = "") -> list[Pro]: ...


def clean_pros(raw: object) -> tuple[Pro, ...]:
    """At most ``MOST``, each with a name; a website only as its http(s) link
    (no tracking), a license only as its digits, and no citation markup."""

    out: list[Pro] = []
    for p in raw if isinstance(raw, list) else []:
        if not isinstance(p, dict):
            continue
        name = _plain(str(p.get("name") or ""), 80)
        if not name or any(o.name.casefold() == name.casefold() for o in out):
            continue
        found = _LICENSE.search(str(p.get("license") or ""))
        out.append(Pro(
            name, _site(str(p.get("website") or "")), _plain(str(p.get("phone") or ""), 30),
            found.group(0) if found else "", _plain(str(p.get("why") or ""), 160),
        ))  # fmt: skip
        if len(out) == MOST:
            break
    return tuple(out)


#: Trades whose work can disturb old paint, so a pre-1978 house asks for RRP.
LEAD_TRADES = frozenset({"painter", "general", "stucco"})
#: Or a job asked about in words like these, whatever the trade.
LEAD_WORDS = re.compile(
    r"\b(paint\w*|sand\w*|scrap\w*|strip(?!\s+light)\w*|demo\w*|tear\w*|window\w*|trim|frames?)\b",
    re.IGNORECASE,
)


def asked_job(trade: str, what: str) -> HouseItem:
    """A job asked about by text that isn't on the house list ("find a plumber
    for the kitchen sink"), so the reply and draft read like a listed one."""

    name = " ".join(what.split())[:200] or f"{TRADES[trade].name} work"
    return HouseItem(
        key=f"asked:{trade}", name=name[0].upper() + name[1:], group="asked", every=0,
        low=0, high=0, reason="", source="asked by text",
        detail=Detail(how="", diy="", hired="", who=PRO, trade=trade,
                      lead=trade in LEAD_TRADES or bool(LEAD_WORDS.search(what))),
    )  # fmt: skip


def needs_pro(item: HouseItem) -> bool:
    return bool(detail(item).trade) and detail(item).who != DIY


def draft(item: HouseItem, profile: HouseProfile) -> str:
    """A request Cam can copy and send himself; Oma never sends it."""

    house = profile.kind or "house"
    built = f", built about {profile.built}" if profile.built else ""
    lead = (
        " It's a pre-1978 house, so please confirm you're EPA lead-safe (RRP) certified."
        if profile.built and profile.built < LEAD_BEFORE and detail(item).lead
        else ""
    )
    return (
        f"Hi, I'm looking for a quote: {item.name[0].lower()}{item.name[1:]} at our {house}"
        f"{built}, in {profile.near}. Could you send a written, itemized quote, your CSLB "
        f"license number and proof of insurance?{lead} Thanks, Cameron"
    )


def pros_text(item: HouseItem, found: ProList, profile: HouseProfile) -> str:
    """Oma's reply: the names, why each is listed, what to ask and check, how
    reliable it is, and a draft request he sends himself."""

    trade = found.trade
    lines = [f"{trade.name}s near {found.near} for \"{item.name}\" (looked up "
             f"{found.found_on:%b %-d}):"]  # fmt: skip
    if not found.pros:
        lines.append("I couldn't find any with a license shown. Ask neighbours or Nextdoor.")
    for n, p in enumerate(found.pros, 1):
        bits = [b for b in (p.website, p.phone, f"license {p.license}" if p.license else "") if b]
        lines.append(f"{n}. {p.name}" + (f" ({', '.join(bits)})" if bits else "")
                     + (f". {p.why}" if p.why else ""))  # fmt: skip
    ask = list(ASK) + (["EPA lead-safe (RRP) certification"]
                       if lead_flag(item, profile.built) else [])  # fmt: skip
    lines.append(f"Look for: {trade.license}. Check it at {trade.check}")
    lines.append("Ask each for " + "; ".join(ask) + ". Get 2 or 3 quotes.")
    lines.append(RELIABILITY)
    lines.append("A request you can send yourself (I won't send it):")
    lines.append(draft(item, profile))
    return "\n".join(lines)


def pros_sms(item: HouseItem, found: ProList, profile: HouseProfile) -> str:
    """``pros_text`` sized for one text (under 640 characters): why each is
    listed is cut short (or left out if it won't fit), and the draft comes when
    he asks for it."""

    trade = found.trade
    rrp = ", lead-safe (RRP)" if lead_flag(item, profile.built) else ""

    def said(why_size: int) -> str:
        lines = [
            f'{trade.name}s near {profile.zip or profile.city or "you"} for "{item.name[:50]}":'
        ]
        if not found.pros:
            lines.append("I couldn't find any with a license shown. Ask neighbours or Nextdoor.")
        for n, p in enumerate(found.pros, 1):
            bits = [b for b in (p.phone, f"lic {p.license}" if p.license else "") if b]
            why = p.why if len(p.why) <= why_size else p.why[: why_size - 1].rstrip() + "…"
            lines.append(f"{n}. {p.name[:40]}" + (f" ({', '.join(bits)})" if bits else "")
                         + (f": {why}" if why and why_size else ""))  # fmt: skip
        site = (urlsplit(trade.check).hostname or "").removeprefix("www.")
        lines.append(f"Look for {trade.license}; check at {site}. "
                     f"Ask for insurance{rrp} and a written quote.")  # fmt: skip
        lines.append(
            "Names to check, not recommendations: license, insurance, reviews unconfirmed."
        )
        lines.append('Reply "draft" for a request to send yourself.')
        return "\n".join(lines)

    for size in (50, 30, 0):
        text = said(size)
        if len(text) < 640:
            return text
    return text[:639]


class HouseholdHousePros:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        finder: FindPros | None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._finder = finder
        self._clock = clock
        self._reminders = HouseholdReminders(sessions, clock=clock)

    @property
    def ready(self) -> bool:
        return self._finder is not None

    async def kept(self, business_id: UUID, near: str) -> dict[str, ProList]:
        """Each trade's last lookup still kept, for where the house is now."""

        now = self._clock()
        zone = await self._reminders.zone(business_id)
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdHouseProsRecord).where(
                    HouseholdHouseProsRecord.business_id == business_id,
                    HouseholdHouseProsRecord.found_at > now - KEEP,
                    HouseholdHouseProsRecord.near == near,
                )
            )
            return {
                r.trade: ProList(TRADES[r.trade], r.near, r.found_at.astimezone(zone).date(),
                                 clean_pros(r.pros))
                for r in rows if r.trade in TRADES
            }  # fmt: skip

    async def find(
        self, business_id: UUID, key: str, profile: HouseProfile, *, again: bool = False
    ) -> ProList:
        item = (await HouseholdHouse(self._sessions).house_list(business_id)).by_key.get(key)
        if item is None:
            raise HouseError("I don't have that house job.")
        if not needs_pro(item):
            raise HouseError(f'"{item.name}" is a DIY job; no pro needed.')
        return await self.find_trade(business_id, detail(item).trade, profile, again=again)

    async def find_trade(
        self, business_id: UUID, key: str, profile: HouseProfile, *, again: bool = False
    ) -> ProList:
        """Up to 3 pros of one trade near the house, kept per trade for KEEP."""

        trade = TRADES[key]
        near = profile.near
        now = self._clock()
        async with self._sessions() as session:
            row = await session.get(HouseholdHouseProsRecord, (business_id, trade.key))
        zone = await self._reminders.zone(business_id)
        if row is not None and row.near == near:
            age = now - row.found_at
            if age < AGAIN or (age < KEEP and not again):
                return ProList(trade, near, row.found_at.astimezone(zone).date(),
                               clean_pros(row.pros))  # fmt: skip
        if self._finder is None:
            raise ProLookupError("Looking up pros isn't set up yet.")
        pros = clean_pros([p.__dict__ for p in await self._finder(trade, near, profile.city)])
        async with self._sessions() as session, session.begin():
            row = await session.get(
                HouseholdHouseProsRecord, (business_id, trade.key), with_for_update=True
            )
            if row is None:
                row = HouseholdHouseProsRecord(business_id=business_id, trade=trade.key)
                session.add(row)
            row.near, row.pros, row.found_at = near, [p.__dict__ for p in pros], now
        return ProList(trade, near, now.astimezone(zone).date(), pros)
