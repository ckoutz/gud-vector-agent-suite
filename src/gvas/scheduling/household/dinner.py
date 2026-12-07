"""Oma's nightly dinner ideas: at 3:30 PM, three ideas (mostly favourites, one
new); each person who has food notes votes 1, 2, 3 or none (Cam by text,
anyone at the screen by tap). A match wins; after 45 minutes a lone vote wins;
no match gets one fresh round, then "Want me to choose?". The winner's
ingredients go on the shopping list, less the staples always on hand."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.groceries import HouseholdGroceries
from gvas.scheduling.household.morning import HouseholdMorning
from gvas.scheduling.household.records import (
    HouseholdDinnerPrefsRecord,
    HouseholdDinnerRoundRecord,
    HouseholdDinnerSettingsRecord,
)
from gvas.scheduling.household.reminders import (
    HouseholdReminders,
    ReminderTexter,
    in_quiet_hours,
)

logger = logging.getLogger(__name__)

SEND_AT, SEND_UNTIL = time(15, 30), time(18)
VOTE_WAIT = timedelta(minutes=45)
ROUNDS = 2
OPEN, ASK_CHOOSE, DECIDED, LAPSED = "open", "ask_choose", "decided", "lapsed"
PICK = -1  # "just pick for us"

_NUMBER = re.compile(r"^\s*(?:#|no\.?\s*|number\s*|option\s*)?([123])\s*[.!)]?\s*$", re.I)
_NONE = re.compile(r"^\s*(?:none|no|nope|neither|nah|none of (?:them|those|these))\b", re.I)
_PICK = re.compile(
    r"\b(?:just pick|you pick|you choose|pick for us|choose for us|surprise us|"
    r"dealer'?s choice|whatever you (?:want|think)|you decide)\b",
    re.I,
)


def parse_vote(text: str) -> int | None:
    """1-3, 0 for none of them, ``PICK``, or None for anything else."""

    if _PICK.search(text):
        return PICK
    if number := _NUMBER.match(text):
        return int(number.group(1))
    return 0 if _NONE.match(text) else None


@dataclass(frozen=True)
class Idea:
    title: str
    minutes: int
    ingredients: tuple[str, ...]
    new: bool = False


@dataclass(frozen=True)
class Prefs:
    member_id: UUID
    name: str
    diet: str = ""
    dislikes: str = ""
    favourites: str = ""
    minutes: int = 45


@dataclass(frozen=True)
class DinnerRound:
    id: UUID
    day: date
    round: int
    options: tuple[Idea, ...]
    votes: dict[UUID, int]
    state: str
    winner: int | None
    said: str
    opened_at: datetime
    voters: dict[UUID, str] = field(default_factory=dict)

    @property
    def tonight(self) -> Idea | None:
        return self.options[self.winner - 1] if self.winner else None


class DinnerIdeas(Protocol):
    async def suggest(
        self, *, people: Sequence[Prefs], cook: str | None, minutes: int,
        recent: Sequence[str], turned_down: Sequence[str], today: date,
    ) -> list[Idea]:  # fmt: skip
        """Three ideas: mostly favourites, one new (``new``), within everyone's notes."""
        ...


def _ideas(raw: str) -> tuple[Idea, ...]:
    return tuple(
        Idea(o["title"], int(o["minutes"]), tuple(o["ingredients"]), bool(o.get("new")))
        for o in json.loads(raw)
    )


def _list(ideas: Sequence[Idea]) -> str:
    return "\n".join(
        f"{n}. {idea.title} ({idea.minutes} min)" + (" (new)" if idea.new else "")
        for n, idea in enumerate(ideas, 1)
    )


class HouseholdDinner:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        ideas: DinnerIdeas | None,
        *,
        flying: Callable[[UUID, date], Awaitable[bool]] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._ideas = ideas
        self._flying = flying
        self._clock = clock
        self._reminders = HouseholdReminders(sessions, clock=clock)
        self._groceries = HouseholdGroceries(sessions, clock=clock)
        self._nudges = HouseholdMorning(sessions, clock=clock)

    # Setup, from the screen's Settings.

    async def prefs(self, business_id: UUID) -> list[Prefs]:
        names = await self._reminders.names(business_id)
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdDinnerPrefsRecord).where(
                    HouseholdDinnerPrefsRecord.business_id == business_id
                )
            )
            return [
                Prefs(r.member_id, names.get(r.member_id, ""), r.diet, r.dislikes,
                      r.favourites, r.minutes)
                for r in rows if r.member_id in names
            ]  # fmt: skip

    async def set_prefs(self, business_id: UUID, prefs: Prefs) -> None:
        if prefs.member_id not in await self._reminders.names(business_id):
            raise ValueError("That person isn't in this household.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdDinnerPrefsRecord, prefs.member_id)
            if row is None:
                row = HouseholdDinnerPrefsRecord(member_id=prefs.member_id)
                session.add(row)
            row.business_id = business_id
            row.diet, row.dislikes = prefs.diet[:500], prefs.dislikes[:500]
            row.favourites = prefs.favourites[:2000]
            row.minutes = max(10, min(240, prefs.minutes))

    async def setup(self, business_id: UUID) -> tuple[dict[int, UUID], list[str]]:
        """Who cooks each weekday (0 is Monday), and the staples always on hand."""

        async with self._sessions() as session:
            row = await session.get(HouseholdDinnerSettingsRecord, business_id)
        if row is None:
            return {}, []
        cooks = {int(day): UUID(member) for day, member in json.loads(row.cooks).items()}
        return cooks, [s.strip() for s in row.staples.split(",") if s.strip()]

    async def set_setup(
        self, business_id: UUID, cooks: Mapping[int, UUID], staples: Sequence[str]
    ) -> None:
        names = await self._reminders.names(business_id)
        if any(day not in range(7) or member not in names for day, member in cooks.items()):
            raise ValueError("Pick a person from this household for each day.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdDinnerSettingsRecord, business_id)
            if row is None:
                row = HouseholdDinnerSettingsRecord(business_id=business_id)
                session.add(row)
            row.cooks = json.dumps({str(day): str(member) for day, member in cooks.items()})
            row.staples = ", ".join(s.strip() for s in staples if s.strip())[:1000]

    # Rounds.

    async def tonight(self, business_id: UUID) -> DinnerRound | None:
        """Today's latest round, for the screen and for text replies."""

        zone = await self._reminders.zone(business_id)
        today = self._clock().astimezone(zone).date()
        async with self._sessions() as session:
            row = await session.scalar(
                select(HouseholdDinnerRoundRecord)
                .where(HouseholdDinnerRoundRecord.business_id == business_id,
                       HouseholdDinnerRoundRecord.day == today)
                .order_by(HouseholdDinnerRoundRecord.round.desc())
                .limit(1)
            )  # fmt: skip
        if row is None:
            return None
        voters = {p.member_id: p.name for p in await self.prefs(business_id)}
        return DinnerRound(
            row.id, row.day, row.round, _ideas(row.options),
            {UUID(k): v for k, v in json.loads(row.votes).items()}, row.state, row.winner,
            row.said, row.opened_at, voters,
        )  # fmt: skip

    async def _open(self, business_id: UUID, today: date, number: int) -> DinnerRound | None:
        if self._ideas is None:
            return None
        people = await self.prefs(business_id)
        cooks, _ = await self.setup(business_id)
        names = {p.member_id: p.name for p in people} | await self._reminders.names(business_id)
        cook = names.get(cooks[today.weekday()]) if today.weekday() in cooks else None
        cook_minutes = next((p.minutes for p in people if p.name == cook), 45)
        recent, turned_down = await self._history(business_id, today)
        ideas = await self._ideas.suggest(
            people=people, cook=cook, minutes=cook_minutes, recent=recent,
            turned_down=turned_down, today=today,
        )  # fmt: skip
        if len(ideas) < 3:
            return None
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdDinnerRoundRecord(
                    id=uuid4(), business_id=business_id, day=today, round=number,
                    options=json.dumps([{"title": i.title, "minutes": i.minutes,
                                         "ingredients": list(i.ingredients), "new": i.new}
                                        for i in ideas[:3]]),
                    votes="{}", state=OPEN, opened_at=self._clock(),
                )
            )  # fmt: skip
        return await self.tonight(business_id)

    async def _history(self, business_id: UUID, today: date) -> tuple[list[str], list[str]]:
        async with self._sessions() as session:
            rows = list(
                await session.scalars(
                    select(HouseholdDinnerRoundRecord).where(
                        HouseholdDinnerRoundRecord.business_id == business_id,
                        HouseholdDinnerRoundRecord.day >= today - timedelta(days=14),
                    )
                )
            )
        recent: list[str] = []
        turned_down: list[str] = []
        for row in rows:
            ideas = _ideas(row.options)
            for n, idea in enumerate(ideas, 1):
                (recent if row.winner == n else turned_down).append(idea.title)
        return recent, turned_down

    async def _save(self, plan: DinnerRound, **values: object) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdDinnerRoundRecord, plan.id, with_for_update=True)
            if row is None:
                return
            for name, value in values.items():
                setattr(row, name, value)

    async def _text(self, texter: ReminderTexter | None, business_id: UUID, text: str,
                    key: str, *, flying: bool) -> None:  # fmt: skip
        if texter is None or flying:
            return
        zone = await self._reminders.zone(business_id)
        now = self._clock().astimezone(zone)
        if in_quiet_hours(now, zone):
            return
        if not await self._nudges.claim(business_id, key, now.date(), counts=True):
            return
        for recipient in await self._reminders.recipients(business_id):
            await texter.send(business_id, recipient.phone, text, key=f"{key}:{recipient.phone}")

    async def _is_flying(self, business_id: UUID, today: date) -> bool:
        return self._flying is not None and await self._flying(business_id, today)

    async def vote(
        self, business_id: UUID, member_id: UUID, pick: int,
        texter: ReminderTexter | None = None,
    ) -> str:  # fmt: skip
        """A vote from a text or a tap; says what happens next."""

        plan = await self.tonight(business_id)
        if plan is None or plan.state in (DECIDED, LAPSED):
            return "There's no dinner vote going right now."
        if member_id not in plan.voters:
            return "Only people with food notes in Settings vote on dinner."
        if pick == PICK or (plan.state == ASK_CHOOSE and pick in (1, 2, 3)):
            choice = pick if pick in (1, 2, 3) else self._oma_pick(plan)
            return await self._decide(business_id, plan, choice, "Oma picked", texter)
        if plan.state == ASK_CHOOSE:
            return 'Reply "just pick for us" and I\'ll choose.'
        votes = {**plan.votes, member_id: pick}
        await self._save(plan, votes=json.dumps({str(k): v for k, v in votes.items()}))
        plan = await self.tonight(business_id)
        assert plan is not None
        said = await self._settle(business_id, plan, texter, timed_out=False)
        name = plan.voters[member_id]
        return said or (f"Got {name}'s vote: " + (plan.options[pick - 1].title if pick else "none"))

    @staticmethod
    def _oma_pick(plan: DinnerRound) -> int:
        votes = [v for v in plan.votes.values() if v in (1, 2, 3)]
        return max(votes, key=votes.count) if votes else 1

    async def _settle(
        self, business_id: UUID, plan: DinnerRound, texter: ReminderTexter | None,
        *, timed_out: bool,
    ) -> str:  # fmt: skip
        if plan.state != OPEN:
            return ""
        voted = {m: v for m, v in plan.votes.items() if m in plan.voters}
        everyone = len(voted) == len(plan.voters)
        picks = {v for v in voted.values() if v}
        if everyone and len(picks) == 1 and all(voted.values()):
            return await self._decide(business_id, plan, picks.pop(), "Everyone picked", texter)
        if not everyone and not timed_out:
            return ""
        if not everyone and len(voted) == 1 and picks:
            [(member, pick)] = voted.items()
            missing = ", ".join(n for m, n in plan.voters.items() if m != member)
            why = f"{missing} didn't vote, so {plan.voters[member]}'s pick wins"
            return await self._decide(business_id, plan, pick, why, texter)
        if not voted:
            await self._save(plan, state=LAPSED, decided_at=self._clock())
            return ""
        flying = await self._is_flying(business_id, plan.day)
        if plan.round < ROUNDS:
            await self._save(plan, state=LAPSED, decided_at=self._clock(), said="No match.")
            fresh = await self._open(business_id, plan.day, plan.round + 1)
            if fresh is None:
                return ""
            text = "No match, so here are three more:\n" + _list(fresh.options)
            text += '\nReply 1, 2, 3, "none" or "just pick for us".'
            await self._text(texter, business_id, text, f"dinner:{plan.day}:{fresh.round}",
                             flying=flying)  # fmt: skip
            return text
        text = "Still no match. Want me to choose?"
        await self._save(plan, state=ASK_CHOOSE, said=text)
        await self._text(texter, business_id, text, f"dinner:{plan.day}:choose", flying=flying)
        return text

    async def _decide(
        self, business_id: UUID, plan: DinnerRound, pick: int, why: str,
        texter: ReminderTexter | None,
    ) -> str:  # fmt: skip
        idea = plan.options[pick - 1]
        _, staples = await self.setup(business_id)
        have = {s.casefold() for s in staples} | {
            g.text.casefold() for g in await self._groceries.items(business_id)
        }
        missing = [i for i in idea.ingredients if i.casefold() not in have]
        if missing:
            await self._groceries.add(business_id, missing, by="Oma")
        text = f"Tonight: {idea.title}. {why}."
        if missing:
            text += " Added " + ", ".join(missing) + " to the shopping list."
        await self._save(plan, state=DECIDED, winner=pick, said=text, decided_at=self._clock())
        flying = await self._is_flying(business_id, plan.day)
        await self._text(texter, business_id, text, f"dinner:{plan.day}:tonight", flying=flying)
        return text

    async def send_due(self, texter: ReminderTexter | None) -> None:
        """The worker's round: open today's ideas at 3:30, settle after 45 minutes."""

        async with self._sessions() as session:
            households = set(await session.scalars(select(HouseholdDinnerPrefsRecord.business_id)))
        for business_id in sorted(households):
            try:
                await self._due(business_id, texter)
            except Exception:
                logger.exception("household dinner round failed; retrying next round")

    async def _due(self, business_id: UUID, texter: ReminderTexter | None) -> None:
        zone = await self._reminders.zone(business_id)
        now = self._clock().astimezone(zone)
        plan = await self.tonight(business_id)
        if plan is None:
            if not SEND_AT <= now.time() < SEND_UNTIL:
                return
            opened = await self._open(business_id, now.date(), 1)
            if opened is None:
                return
            text = "Dinner ideas:\n" + _list(opened.options)
            text += '\nReply 1, 2, 3, "none" or "just pick for us".'
            flying = await self._is_flying(business_id, now.date())
            await self._text(texter, business_id, text, f"dinner:{now.date()}:1", flying=flying)
        elif plan.state == OPEN and self._clock() - plan.opened_at >= VOTE_WAIT:
            await self._settle(business_id, plan, texter, timed_out=True)


def flying_today(
    sessions: async_sessionmaker[AsyncSession],
) -> Callable[[UUID, date], Awaitable[bool]]:
    """Whether Cam has a flight set for the day (the screen's plane panel or a text)."""

    from gvas.scheduling.household.flights import HouseholdFlights

    flights = HouseholdFlights(sessions, None)

    async def flying(business_id: UUID, day: date) -> bool:
        return await flights.today(business_id, day) is not None

    return flying
