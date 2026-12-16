"""A made-up household house list for tests: the starting list plus a few
made-up watch-list jobs and one-time fixes, as a household would load its own."""

from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.house_details import DIY, EITHER, PRO
from gvas.scheduling.household.house_jobs import FIX, Detail, HouseItem
from gvas.scheduling.household.house_list import STARTER, HouseList, house_list_raw
from gvas.scheduling.household.records import HouseholdSettingsRecord

REPORT = "Test inspection"
_S = "Since the test inspection, "


def _watch(key: str, name: str, every: int, low: int, high: int, detail: Detail,
           **kw: object) -> HouseItem:  # fmt: skip
    return HouseItem(key, name, "watch", every, low, high, f"Noted in the test report: {name}.",
                     REPORT, detail=detail, report=True, **kw)  # type: ignore[arg-type]  # fmt: skip


CO_ALARMS = HouseItem(
    "co_alarms_install", "Put in carbon monoxide alarms", "safety", 3, 3, 3,
    "The test report found no CO alarms.", REPORT, FIX,
    ask=_S + "were CO alarms put in? When, and by whom?",
    detail=Detail("Put one outside each sleeping area.", "$25-50 each", "$150-300 hardwired",
                  EITHER, "electrician"),
    report=True,
)  # fmt: skip
WATCH = (
    _watch("roof_check", "Have a roofer look at the roof", 12, 12, 24,
           Detail("A roofer walks it.", "", "$300-900", PRO, "roofer")),
    _watch("roof_plan", "Plan the roof replacement", 12, 12, 12,
           Detail("Get quotes.", "", "$15,000-30,000", PRO, "roofer"), kind=FIX,
           ask=_S + "was the roof replaced?"),
    _watch("sewer_clear", "Clear roots from the sewer line", 12, 12, 24,
           Detail("A plumber cables the line.", "", "$200-500", PRO, "plumber")),
    _watch("sewer_replace", "Replace the sewer line", 6, 6, 6,
           Detail("A plumber replaces the line.", "", "$5,000-15,000", PRO, "plumber"),
           kind=FIX, ask=_S + "was the sewer line replaced?", ends=("sewer_clear",)),
    _watch("furnace_service", "Furnace service", 12, 12, 24,
           Detail("A tech cleans and checks it.", "", "$150-300", PRO, "hvac")),
    _watch("seismic_bracing", "Brace the house to its foundation", 6, 6, 6,
           Detail("A contractor bolts the sill plate.", "", "$3,000-7,000", PRO, "general"),
           kind=FIX, ask=_S + "was the house braced?"),
    _watch("termite", "Termite inspection", 24, 12, 36,
           Detail("An inspector checks for termites.", "", "$100-250", PRO, "pest")),
    _watch("tub_drain", "Reseal the tub drain", 6, 6, 6,
           Detail("A plumber reseals it.", "", "$150-400", PRO, "plumber", lead=True),
           kind=FIX, ask=_S + "was the tub drain resealed?"),
    _watch("exterior_paint", "Paint the outside trim", 60, 60, 84,
           Detail("Scrape, prime and paint.", "$200-500", "$4,000-9,000", EITHER, "painter",
                  lead=True)),
    _watch("chimney", "Have the chimney swept", 12, 12, 12,
           Detail("A sweep cleans it.", "", "$200-400", PRO, "chimney"), on=False),
)  # fmt: skip
_heater = STARTER.by_key["heater_replace"]
FAKE = replace(
    STARTER,
    items=(CO_ALARMS, *(i for i in STARTER.items if i.group == "safety"), *WATCH,
           *(replace(i, hint="about 3 years old, confirm") if i is _heater else i
             for i in STARTER.items if i.group != "safety")),
    groups={**STARTER.groups, "watch": "Watch list (test report)"},
    intro="Oma's house jobs: one or two a week, safety and the test report's watch list first.",
)  # fmt: skip
BY_KEY = FAKE.by_key
assert {DIY, EITHER, PRO} >= {i.detail.who for i in FAKE.items if i.detail}


async def keep_fake_list(
    factory: async_sessionmaker[AsyncSession], business_id: object, house: HouseList = FAKE
) -> None:
    async with factory() as session, session.begin():
        row = await session.get(HouseholdSettingsRecord, business_id)
        if row is None:
            row = HouseholdSettingsRecord(
                business_id=business_id, place="", updated_at=datetime.now(UTC)
            )
            session.add(row)
        row.house_list = house_list_raw(house)
