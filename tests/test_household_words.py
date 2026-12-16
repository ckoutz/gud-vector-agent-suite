"""A household's own words for Oma: from its member list, house profile and
privately kept words (nothing reads them yet)."""

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.records import HouseholdSettingsRecord
from gvas.scheduling.household.reminders import HouseholdReminders
from gvas.scheduling.household.words import (
    HouseholdWords,
    Member,
    Words,
    WordsError,
    kept_words_of,
    words_of,
)
from scheduling_fixtures import seed_business

LA = "America/Los_Angeles"
FAMILY = (
    Member("Family", is_group=True),
    Member("Riley", ("Ri",)),
    Member("Jordan", ("Jordy", "Jordan")),
    Member("Pip", ("Pipster",), does_chores=False),
)
KEPT = (("dentist of Shelbyville", "dentist of Riverton"),)
EXAMPLES = "Alex, Alexander, Sam, Biscuit, Springfield; dentist of Shelbyville"


def test_the_examples_become_the_households_own_people() -> None:
    # Nobody here may be texted, so the first member who does chores leads.
    assert words_of(FAMILY, "Shelbyton", KEPT).fixed(EXAMPLES) == (
        "Riley, Ri, Jordan, Pip, Shelbyton; dentist of Riverton"
    )
    assert words_of(FAMILY).fixed("Alexandra and Samuel") == "Alexandra and Samuel"


def test_the_one_oma_texts_is_the_example_wherever_they_are_listed() -> None:
    words = words_of((FAMILY[1], Member("Cam", ("Cameron",)), FAMILY[3]))
    assert words.fixed(EXAMPLES) == "Cam, Cameron, Riley, Pip, Springfield; dentist of Shelbyville"


def test_missing_people_keep_the_examples() -> None:
    assert words_of(()).fixed(EXAMPLES) == EXAMPLES
    assert Words().fixed(EXAMPLES) == EXAMPLES


def test_replies_change_only_omas_own_sentences() -> None:
    words = words_of(FAMILY)
    assert words.replied("Alex can't have to-dos. Say Alex, Sam or Family instead.") == (
        "Alex can't have to-dos. Say Riley, Jordan or Family instead."
    )
    assert words.replied("Add \"Sam's party\" to Alex's calendar?") == (
        "Add \"Sam's party\" to Alex's calendar?"
    )
    assert words.replied("Show flight EJA917 as Alex's flight today?") == (
        "Show flight EJA917 as Riley's flight today?"
    )


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"version": 1},
        {"version": 2, "swaps": []},
        {"version": 1, "swaps": [["", "x"]]},
        {"version": 1, "swaps": [["a", "b", "c"]]},
        {"version": 1, "swaps": [["a", 1]]},
        {"version": 1, "swaps": [["a", "b"], ["a", "c"]]},
        {"version": 1, "swaps": [["like Alex", "x"]]},
        {"version": 1, "swaps": [["a", "b"]] * 21},
        {"version": 1, "swaps": [], "extra": 1},
    ],
)
def test_kept_words_refuse_what_cant_be_used(raw: Any) -> None:
    with pytest.raises(WordsError):
        kept_words_of(raw)


@pytest.mark.asyncio
async def test_a_household_s_words_come_from_its_members_profile_and_kept_words(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    sf = session_factory
    business_id = await seed_business(sf, "household")
    calendar, reminders = HouseholdCalendar(sf), HouseholdReminders(sf)
    await calendar.add_member(business_id, name="Family", time_zone=LA, is_group=True)
    riley = await calendar.add_member(business_id, name="Riley", time_zone=LA)
    await calendar.add_member(business_id, name="Jordan", time_zone=LA)
    pip = await calendar.add_member(business_id, name="Pip", time_zone=LA)
    await reminders.set_aliases(business_id, riley, ["Ri"])
    await reminders.set_does_chores(business_id, pip, on=False)
    async with sf() as session, session.begin():
        session.add(
            HouseholdSettingsRecord(
                business_id=business_id,
                house_profile={"zip": "12345", "city": "Shelbyton", "state": "CA", "saved": True},
                updated_at=datetime.now(UTC),
            )
        )
    await HouseholdWords(sf).keep(business_id, KEPT)
    assert await HouseholdWords(sf).of(business_id) == Words(
        (("Alex", "Riley"), ("Alexander", "Ri"), ("Sam", "Jordan"), ("Biscuit", "Pip"),
         ("Springfield", "Shelbyton")),
        KEPT,
    )  # fmt: skip
    other = await seed_business(sf, "household")
    with pytest.raises(WordsError, match="no settings"):
        await HouseholdWords(sf).keep(other, KEPT)
    assert await HouseholdWords(sf).of(other) == Words()
