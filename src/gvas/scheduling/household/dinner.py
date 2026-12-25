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

from gvas.scheduling.household.groceries import GroceryError, HouseholdGroceries
from gvas.scheduling.household.morning import HouseholdMorning
from gvas.scheduling.household.records import (
    HouseholdDinnerPrefsRecord,
    HouseholdDinnerRoundRecord,
    HouseholdDinnerSettingsRecord,
)
from gvas.scheduling.household.reminders import (
    TELEGRAM_ADDRESS_PREFIX,
    HouseholdReminders,
    ReminderTexter,
    in_quiet_hours,
    may_text,
)

logger = logging.getLogger(__name__)

SEND_AT, SEND_UNTIL = time(15, 30), time(18)
VOTE_WAIT = timedelta(minutes=45)
ROUNDS = 2
OPEN, ASK_CHOOSE, DECIDED, LAPSED = "open", "ask_choose", "decided", "lapsed"
PICK = -1  # "just pick for us"

# A whole reply only, so "can you pick up milk?" or "no, move it to 7" stay with Oma.
_FILLER = r"(?:(?:ugh|ok|okay|hmm|honestly|just|please|oma)[,\s]+)*"
_END = r"[\s.!?)]*(?:(?:lol|please|thanks|thx|haha)[\s.!?)]*)?$"
_NUMBER = re.compile(rf"^\s*{_FILLER}(?:#|no\.?\s*|number\s*|option\s*)?([123]){_END}", re.I)
_NONE = re.compile(
    rf"^\s*{_FILLER}(?:none|no|nope|neither|nah|none of (?:them|those|these)){_END}", re.I
)
_PICK = re.compile(
    rf"^\s*{_FILLER}(?:just )?(?:pick for us|choose for us|you pick|you choose|you decide|"
    rf"surprise us|dealer'?s choice|whatever you (?:want|think)|pick one|pick|choose|"
    rf"(?:pick|choose) for us)(?: oma)?{_END}",
    re.I,
)


def parse_vote(text: str) -> int | None:
    """1-3, 0 for none of them, ``PICK``, or None for anything else."""

    if _PICK.match(text):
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
                .order_by(
                    (HouseholdDinnerRoundRecord.state == DECIDED).desc(),
                    HouseholdDinnerRoundRecord.round.desc(),
                )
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

    async def _open(self, business_id: UUID, today: date, number: int) -> UUID | None:
        """The new round's id, or None when no ideas came."""

        if self._ideas is None:
            return None
        people = await self.prefs(business_id)
        cooks, _ = await self.setup(business_id)
        names = {p.member_id: p.name for p in people} | await self._reminders.names(business_id)
        cook = names.get(cooks[today.weekday()]) if today.weekday() in cooks else None
        cook_minutes = next((p.minutes for p in people if p.name == cook), 45)
        recent, turned_down = await self._history(business_id, today)
        try:
            ideas = await self._ideas.suggest(
                people=people, cook=cook, minutes=cook_minutes, recent=recent,
                turned_down=turned_down, today=today,
            )  # fmt: skip
        except Exception:
            logger.warning("no dinner ideas this time", exc_info=True)
            return None
        if len(ideas) < 3:
            return None
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdDinnerRoundRecord(
                    id=(opened := uuid4()), business_id=business_id, day=today, round=number,
                    options=json.dumps([{"title": i.title, "minutes": i.minutes,
                                         "ingredients": list(i.ingredients), "new": i.new}
                                        for i in ideas[:3]]),
                    votes="{}", state=OPEN, opened_at=self._clock(),
                )
            )  # fmt: skip
        return opened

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

    async def _save(self, plan: DinnerRound, **values: object) -> bool:
        """Only while the round is still as read; False when another reply moved it on."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdDinnerRoundRecord, plan.id, with_for_update=True)
            if row is None or row.state != plan.state:
                return False
            for name, value in values.items():
                setattr(row, name, value)
            return True

    @staticmethod
    def _notice(plan: DinnerRound) -> tuple[str, str] | None:
        """What Cam is told about where the round stands, and its once-only key."""

        if plan.state == DECIDED:
            return f"dinner:{plan.day}:tonight", plan.said
        if plan.state == ASK_CHOOSE:
            return f"dinner:{plan.day}:choose", plan.said
        if plan.state != OPEN:
            return None
        head = "Dinner ideas:" if plan.round == 1 else "No match, so here are three more:"
        text = f'{head}\n{_list(plan.options)}\nReply 1, 2, 3, "none" or "just pick for us".'
        return f"dinner:{plan.day}:{plan.round}", text

    async def _announce(
        self, business_id: UUID, texter: ReminderTexter | None, *, replied: bool = False
    ) -> str:
        """Tell Cam once (texted, or already in his reply); never when he's flying."""

        plan = await self.tonight(business_id)
        notice = self._notice(plan) if plan else None
        if plan is None or notice is None:
            return ""
        key, text = notice
        if replied:
            await self._nudges.claim(business_id, key, plan.day, counts=False, text=text)
            return text
        if texter is None or await self._is_flying(business_id, plan.day):
            return text
        zone = await self._reminders.zone(business_id)
        if in_quiet_hours(self._clock().astimezone(zone), zone):
            return text
        if await self._nudges.claim(business_id, key, plan.day, counts=True, text=text):
            for recipient in await self._reminders.recipients(business_id):
                # A pilot person is asked only if their vote would count;
                # tonight's pick goes to everyone.
                if (
                    plan.state != DECIDED
                    and (
                        recipient.phone.startswith(TELEGRAM_ADDRESS_PREFIX)
                        or not may_text(recipient.member, recipient.phone)
                    )
                    and recipient.member_id not in plan.voters
                ):
                    continue
                await texter.send(
                    business_id, recipient.phone, text, key=f"{key}:{recipient.phone}"
                )
        return text

    async def _is_flying(self, business_id: UUID, today: date) -> bool:
        return self._flying is not None and await self._flying(business_id, today)

    async def vote(
        self, business_id: UUID, member_id: UUID, pick: int, *, by_text: bool = False
    ) -> str:
        """A vote from a text (the answer is the reply) or a tap (the worker texts Cam)."""

        plan = await self.tonight(business_id)
        if plan is None or plan.state in (DECIDED, LAPSED):
            return "There's no dinner vote going right now."
        if member_id not in plan.voters:
            return "Only people with food notes in Settings vote on dinner."
        if pick == PICK or (plan.state == ASK_CHOOSE and pick in (1, 2, 3)):
            choice = pick if pick in (1, 2, 3) else self._oma_pick(plan)
            await self._decide(business_id, plan, choice, "Oma picked")
        elif plan.state == ASK_CHOOSE:
            return 'Reply "just pick for us" and I\'ll choose.'
        else:
            votes = {**plan.votes, member_id: pick}
            await self._save(plan, votes=json.dumps({str(k): v for k, v in votes.items()}))
            plan = await self.tonight(business_id)
            assert plan is not None
            if not await self._settle(business_id, plan, timed_out=False):
                name = plan.voters[member_id]
                return f"Got {name}'s vote: " + (
                    plan.options[pick - 1].title if pick else "none of them"
                )
        return await self._announce(business_id, None, replied=by_text)

    @staticmethod
    def _oma_pick(plan: DinnerRound) -> int:
        votes = [v for v in plan.votes.values() if v in (1, 2, 3)]
        return max(votes, key=votes.count) if votes else 1

    async def _settle(self, business_id: UUID, plan: DinnerRound, *, timed_out: bool) -> bool:
        """Moves the round on when it can; False while it still waits for votes."""

        if plan.state != OPEN:
            return False
        voted = {m: v for m, v in plan.votes.items() if m in plan.voters}
        everyone = len(voted) == len(plan.voters)
        picks = {v for v in voted.values() if v}
        if everyone and len(picks) == 1 and all(voted.values()):
            await self._decide(business_id, plan, picks.pop(), "Everyone picked")
            return True
        if not everyone and not timed_out:
            return False
        if not everyone and len(voted) == 1 and picks:
            [(member, pick)] = voted.items()
            missing = ", ".join(n for m, n in plan.voters.items() if m != member)
            why = f"{missing} didn't vote, so {plan.voters[member]}'s pick wins"
            await self._decide(business_id, plan, pick, why)
            return True
        if not voted:
            await self._save(plan, state=LAPSED, decided_at=self._clock())
            return True
        if plan.round < ROUNDS and (
            fresh := await self._open(business_id, plan.day, plan.round + 1)
        ):
            if not await self._save(plan, state=LAPSED, decided_at=self._clock(), said="No match."):
                # Decided meanwhile ("just pick for us" while the ideas were coming).
                async with self._sessions() as session, session.begin():
                    row = await session.get(HouseholdDinnerRoundRecord, fresh)
                    if row is not None:
                        await session.delete(row)
            return True
        # Second round, or no fresh ideas to be had: Oma offers to choose from these.
        await self._save(plan, state=ASK_CHOOSE, said="Still no match. Want me to choose?")
        return True

    async def _decide(self, business_id: UUID, plan: DinnerRound, pick: int, why: str) -> None:
        idea = plan.options[pick - 1]
        _, staples = await self.setup(business_id)
        have = {s.casefold() for s in staples} | {
            g.text.casefold() for g in await self._groceries.items(business_id)
        }
        missing = [i for i in idea.ingredients if i.casefold() not in have]
        text = f"Tonight: {idea.title}. {why}."
        decided = await self._save(
            plan, state=DECIDED, winner=pick, said=text, decided_at=self._clock()
        )
        if not decided or not missing:
            return
        try:
            await self._groceries.add(business_id, missing, by="Oma")
            text += " Added " + ", ".join(missing) + " to the shopping list."
        except GroceryError as error:
            text += f" Couldn't add {', '.join(missing)} to the shopping list: {error}"
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdDinnerRoundRecord, plan.id)
            if row is not None:
                row.said = text

    async def send_due(self, texter: ReminderTexter | None) -> None:
        """The worker's round: open today's ideas at 3:30, settle after 45 minutes, and
        text Cam whatever changed since (a tap on the screen included)."""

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
            if await self._open(business_id, now.date(), 1) is None:
                return
        elif plan.state == OPEN and self._clock() - plan.opened_at >= VOTE_WAIT:
            await self._settle(business_id, plan, timed_out=True)
        await self._announce(business_id, texter)


def flying_today(
    sessions: async_sessionmaker[AsyncSession],
) -> Callable[[UUID, date], Awaitable[bool]]:
    """Whether Cam has a flight set for the day (the screen's plane panel or a text)."""

    from gvas.scheduling.household.flights import HouseholdFlights

    flights = HouseholdFlights(sessions, None)

    async def flying(business_id: UUID, day: date) -> bool:
        return await flights.today(business_id, day) is not None

    return flying
