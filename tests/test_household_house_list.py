import argparse
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.interfaces import household_setup
from gvas.scheduling.household.house import HouseError, HouseholdHouse
from gvas.scheduling.household.house_details import DETAILS, REPORTS, ROUGH
from gvas.scheduling.household.house_jobs import GROUP_NAMES, ITEMS, OLD_HOUSE_NOTE
from gvas.scheduling.household.house_list import (
    HouseList,
    HouseListError,
    house_list_of,
    house_list_raw,
)
from gvas.scheduling.household.records import HouseholdSettingsRecord
from test_household_reminders import _household

JOBS = tuple(replace(i, detail=DETAILS[i.key], report=i.source in REPORTS) for i in ITEMS)
THE_LIST = HouseList(
    items=JOBS, groups=GROUP_NAMES, old_house=OLD_HOUSE_NOTE,
    intro="Oma's house jobs: one or two a week.", rough=ROUGH,
)  # fmt: skip


def test_the_list_keeps_everything_through_json() -> None:
    raw = json.loads(json.dumps(house_list_raw(THE_LIST)))
    again = house_list_of(raw)
    assert again == THE_LIST
    assert again.items == JOBS and all(j.detail == DETAILS[j.key] for j in again.items)
    assert [j.key for j in again.items if j.report] == [i.key for i in ITEMS if i.source in REPORTS]
    assert dict(again.groups) == GROUP_NAMES and again.by_key["alarm_test"] == JOBS[1]


def _broken(change: Any) -> dict[str, Any]:
    raw: dict[str, Any] = json.loads(json.dumps(house_list_raw(THE_LIST)))
    change(raw)
    return raw


@pytest.mark.parametrize(
    "change",
    [
        lambda raw: raw.update(version=2),
        lambda raw: raw["items"].append(raw["items"][0]),
        lambda raw: raw["items"][0].update(group="garden"),
        lambda raw: raw["items"][0].update(kind="fix", ask=""),
        lambda raw: raw["items"][0].update(ends=["nowhere"]),
        lambda raw: raw["items"][0].update(every=0),
        lambda raw: raw["items"][0].update(season=[13]),
        lambda raw: raw["items"][0]["detail"].update(trade="astronaut"),
        lambda raw: raw["items"][0]["detail"].update(lead="yes"),
        lambda raw: raw["items"][0].pop("detail"),
        lambda raw: raw["items"][0].update(report="yes"),
        lambda raw: raw["groups"].pop("watch"),
        lambda raw: raw.update(intro=""),
        lambda raw: raw.update(extra=1),
        lambda raw: raw["items"][0].update(seasons=[10]),
        lambda raw: raw["items"][0]["detail"].update(cost="$5"),
    ],
)
def test_a_broken_list_is_refused(change: Any) -> None:
    with pytest.raises(HouseListError):
        house_list_of(_broken(change))


async def _setup(
    monkeypatch: pytest.MonkeyPatch,
    factory: async_sessionmaker[AsyncSession],
    business_id: object,
    path: Path,
    city: str,
) -> None:
    async def dispose() -> None:
        return None

    monkeypatch.setattr(household_setup, "Settings", lambda: SimpleNamespace(database_url=""))
    monkeypatch.setattr(
        household_setup, "create_engine", lambda _: SimpleNamespace(dispose=dispose)
    )
    monkeypatch.setattr(household_setup, "create_session_factory", lambda _: factory)
    await household_setup._run(argparse.Namespace(
        command="house-list", household=str(business_id), file=str(path), city=city, state="CA",
    ))  # fmt: skip


async def test_loading_keeps_the_list_and_the_town_and_nothing_else_changes(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at = datetime(2026, 12, 9, 18, tzinfo=UTC)
    business_id, _ids = await _household(session_factory, lambda: at)  # type: ignore[arg-type]
    house = HouseholdHouse(session_factory, clock=lambda: at)
    small = replace(THE_LIST, items=JOBS[:3])
    with pytest.raises(HouseError, match="Save the house profile first"):
        await house.load_list(business_id, small, city="Springfield", state="CA")

    await house.set_profile(business_id, zip="12345", kind="2-story colonial", built=1950)
    before = await house.profile(business_id)
    jobs = await house.jobs(business_id, at.date())
    path = tmp_path / "house.json"
    path.write_text(json.dumps(house_list_raw(small)))
    await _setup(monkeypatch, session_factory, business_id, path, "Springfield")

    async with session_factory() as session:
        row = await session.get(HouseholdSettingsRecord, business_id)
    assert row is not None and house_list_of(row.house_list) == small
    after = await house.profile(business_id)
    assert (after.city, after.state) == ("Springfield", "CA")
    assert replace(after, city="", state="") == before
    assert await house.jobs(business_id, at.date()) == jobs
    await house.set_profile(business_id, garage="1-car garage")
    assert (await house.profile(business_id)).city == "Springfield"

    path.write_text(json.dumps(_broken(lambda raw: raw.update(version=2))))
    with pytest.raises(SystemExit, match="not a version 1 house list"):
        await _setup(monkeypatch, session_factory, business_id, path, "X")
