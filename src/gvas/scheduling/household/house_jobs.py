"""Oma's starting list of house jobs: typical intervals with a one-line reason
and where the guidance comes from. A household keeps its own list (with any
watch list from reports on its house) in its settings; see ``house_list``.
General guidance, not professional advice; every interval can be changed and
any job turned off."""

from __future__ import annotations

from dataclasses import dataclass

CAVEAT = "General guidance, not professional advice. When in doubt, ask a licensed pro."
OLD_HOUSE_NOTE = (
    "An older house may have lead in old paint and asbestos in some materials "
    "(ceiling texture, old flooring, pipe and duct wrap). Have them tested before sanding, "
    "scraping or tearing anything out."
)

#: Picked first: safety, then the inspection's watch list, then jobs in season,
#: then the rest; cleaning only fills in.
GROUPS = ("safety", "watch", "systems", "outside", "older", "cleaning")
GROUP_NAMES = {
    "safety": "Safety",
    "watch": "Watch list",
    "systems": "Heating, water and appliances",
    "outside": "Outside",
    "older": "Older house",
    "cleaning": "Cleaning and everyday upkeep",
}
REPEAT, FIX = "repeat", "fix"


@dataclass(frozen=True)
class Detail:
    #: Two or three short steps.
    how: str
    #: Materials only, if he does it; empty when it isn't a DIY job.
    diy: str
    #: Hired, all in.
    hired: str
    who: str
    trade: str = ""
    #: The work sands, scrapes, cuts or tears out old material.
    lead: bool = False


@dataclass(frozen=True)
class HouseItem:
    key: str
    name: str
    group: str
    #: Months between times (a fix: between check-ins until it's done).
    every: int
    low: int
    high: int
    reason: str
    source: str
    kind: str = REPEAT
    #: Months (1-12) it's done in; empty for any time.
    season: tuple[int, ...] = ()
    #: The one setup question; empty asks "When did you last ...?".
    ask: str = ""
    hint: str = ""
    on: bool = True
    #: Turned off once this (a fix) is done.
    ends: tuple[str, ...] = ()
    #: How it's done, its cost and who does it, when kept with the job.
    detail: Detail | None = None
    #: It came from a report on the house (an inspection, roof, termite or sewer).
    report: bool = False

    @property
    def question(self) -> str:
        asked = self.ask or f"When did you last do this: {self.name[0].lower()}{self.name[1:]}?"
        return f"{asked} ({self.hint})" if self.hint else asked

    @property
    def typical(self) -> str:
        if self.kind == FIX:
            return f"One-time fix; Oma checks in every {_span(self.every)} until it's done"
        if self.low == self.high:
            return f"Every {_span(self.low)}"
        if self.low % 12 == 0 and self.high % 12 == 0:
            return f"Every {self.low // 12} to {self.high // 12} years"
        return f"Every {self.low} to {self.high} months"


def _span(months: int) -> str:
    if months == 12:
        return "year"
    if months % 12 == 0:
        return f"{months // 12} years"
    return "month" if months == 1 else f"{months} months"


SPRING, FALL, WINTER = (3, 4, 5), (9, 10, 11), (12, 1, 2)

ITEMS: tuple[HouseItem, ...] = (
    # Safety
    HouseItem("alarm_test", "Test the smoke and CO alarms", "safety", 1, 1, 1,
              "Press each test button; they're your early warning for fire and gas.", "NFPA"),
    HouseItem("alarm_batteries", "Change the smoke and CO alarm batteries", "safety",
              12, 6, 12,
              "Weak batteries are the main reason alarms fail. Sealed 10-year alarms skip this.",
              "NFPA", ask="When did you last change the smoke and CO alarm batteries?"),
    HouseItem("smoke_replace", "Replace the smoke alarms", "safety", 120, 96, 120,
              "Smoke sensors wear out after about 10 years.", "NFPA",
              ask="When were the smoke alarms put in? The date is on the back."),
    HouseItem("co_replace", "Replace the CO alarms", "safety", 84, 60, 120,
              "CO sensors wear out in 5 to 10 years; the date is on the back.",
              "Manufacturers", ask="When were the CO alarms put in, if there are any?"),
    HouseItem("gfci_test", "Test the GFCI outlets", "safety", 1, 1, 1,
              "Press Test, then Reset, in the kitchen, baths, garage and outside; they cut "
              "power when water gets in.", "ESFI and manufacturers"),
    HouseItem("garage_reverse", "Test the garage door's auto-reverse", "safety", 1, 1, 1,
              "Lay a board under the door: it should stop and go back up, so it can't close "
              "on someone.", "CPSC"),
    HouseItem("dryer_vent", "Clean the dryer vent duct", "safety", 12, 12, 12,
              "Lint in the duct is a common cause of house fires. Empty the lint screen "
              "every load too.", "U.S. Fire Administration"),
    HouseItem("extinguisher", "Check the fire extinguisher", "safety", 12, 6, 12,
              "The needle should be in the green; keep one in the kitchen.", "NFPA"),
    HouseItem("gas_shutoff", "Find the gas shutoff and keep a wrench by it", "safety",
              12, 12, 12,
              "After a big earthquake or a gas smell you may need to shut the gas off fast.",
              "PG&E", ask="Do you know where the gas shutoff is, with a wrench by it?"),
    HouseItem("heater_straps", "Check the water heater's earthquake straps", "safety",
              12, 12, 24,
              "California requires two straps; they keep the tank from tipping and breaking "
              "the gas line.", "California law",
              ask="When were the water heater's earthquake straps last checked?"),
    # Heating, water and appliances
    HouseItem("hvac_filter", "Change the furnace and AC filter", "systems", 3, 1, 3,
              "A clogged filter strains the system; change it sooner after smoky days.",
              "Energy.gov"),
    HouseItem("ac_service", "AC service", "systems", 12, 12, 12,
              "Before the summer heat.", "Energy.gov", season=SPRING,
              ask="When was the AC last serviced?"),
    HouseItem("ac_drain", "Flush the AC condensate drain", "systems", 4, 3, 6,
              "A clogged drain line backs water up into the house.", "Energy.gov"),
    HouseItem("heater_flush", "Flush the water heater", "systems", 12, 12, 12,
              "Sediment builds up in a gas tank and shortens its life.", "Manufacturers",
              ask="When was the water heater last flushed?"),
    HouseItem("heater_anode", "Check the water heater's anode rod", "systems", 36, 24, 48,
              "It wears away instead of the tank; a plumber can check it during a flush.",
              "Manufacturers"),
    HouseItem("heater_replace", "Plan the water heater replacement", "systems", 120, 96, 144,
              "Gas tank heaters usually last 8 to 12 years.", "Manufacturers",
              ask="When was the water heater put in?"),
    HouseItem("garage_lube", "Lube the garage door", "systems", 6, 6, 6,
              "Rollers, hinges and springs, twice a year; it keeps the opener from straining.",
              "Manufacturers"),
    HouseItem("sprinkler_spring", "Sprinklers: check heads and set the summer schedule",
              "systems", 12, 12, 12, "Fix leaks and broken heads before the dry season.",
              "Water districts", season=(3, 4),
              ask="When were the sprinklers last checked?"),
    HouseItem("sprinkler_fall", "Sprinklers: turn them down for the rainy season", "systems",
              12, 12, 12, "No need to water when it rains; it saves water and money.",
              "Water districts", season=(10, 11)),
    # Outside
    HouseItem("gutters", "Clean the gutters and downspouts", "outside", 6, 6, 6,
              "Twice a year; the fall clean before the rains is the important one.",
              "Home inspectors (InterNACHI)", season=(3, 4, 10, 11),
              ask="When were the gutters last cleaned?"),
    HouseItem("fences", "Check the fences and gates", "outside", 12, 12, 12,
              "Loose posts and boards are cheap to fix early.", "Home inspectors (InterNACHI)",
              ask="When were the fences and gates last checked or fixed?"),
    HouseItem("window_seals", "Check the window and door seals", "outside", 12, 12, 12,
              "Keeps drafts and winter rain out.", "Energy.gov", season=(9, 10)),
    # Older house
    HouseItem("electrical", "Electrical panel and outlets check", "older", 60, 36, 60,
              "Older wiring can overheat; look for warm, loose or buzzing outlets.",
              "ESFI", ask="When did an electrician last look at the panel and outlets?"),
    HouseItem("old_pipes", "Check for old galvanized pipes and leaks", "older", 36, 24, 60,
              "Galvanized pipes from the 1950s rust inside and leak.",
              "Home inspectors (InterNACHI)", ask="Have the water pipes been checked or "
              "replaced? When, and by whom?"),
    HouseItem("attic_insulation", "Attic insulation and ventilation check", "older",
              36, 24, 60,
              "Older houses often have thin insulation; vents keep moisture out.",
              "Energy.gov"),
    # Cleaning and everyday upkeep (fillers)
    HouseItem("range_hood", "Clean the range hood filter", "cleaning", 2, 1, 3,
              "Grease in the filter is a fire risk and stops it pulling smoke.",
              "Manufacturers"),
    HouseItem("dishwasher_filter", "Clean the dishwasher filter", "cleaning", 1, 1, 1,
              "Food builds up in it and leaves dishes gritty.", "Manufacturers"),
    HouseItem("disposal", "Freshen the garbage disposal", "cleaning", 1, 1, 1,
              "Ice and a little dish soap; no grease.",
              "Manufacturers"),
    HouseItem("washer_clean", "Run the washing machine's clean cycle", "cleaning", 1, 1, 1,
              "Stops mildew and smells; leave the door open after washes.", "Manufacturers"),
    HouseItem("fridge_coils", "Vacuum the fridge coils", "cleaning", 6, 6, 12,
              "Dusty coils make the fridge work harder.", "Manufacturers"),
    HouseItem("fridge_filter", "Change the fridge water filter", "cleaning", 6, 6, 6,
              "If it has one; old filters stop filtering.", "Manufacturers"),
    HouseItem("fridge_seals", "Check the fridge and freezer door seals", "cleaning",
              12, 12, 12, "A leaky seal wastes power and frosts the freezer.", "Energy.gov"),
    HouseItem("oven_clean", "Clean the oven", "cleaning", 4, 3, 6,
              "A few times a year, or after a big spill.", "Manufacturers"),
    HouseItem("shower_heads", "Descale the shower heads", "cleaning", 3, 3, 3,
              "Hard water clogs the holes; soak them in vinegar.", "Manufacturers"),
    HouseItem("drains_flush", "Flush the drains with hot water", "cleaning", 1, 1, 1,
              "Hot water and baking soda; never harsh drain chemicals with the old clay "
              "sewer line.", "Plumbers"),
    HouseItem("bath_fans", "Clean the bathroom exhaust fans", "cleaning", 12, 12, 12,
              "A dusty fan moves less damp air, and the baths have had moisture.",
              "Manufacturers"),
    HouseItem("window_tracks", "Clean the window tracks and screens", "cleaning", 12, 12, 12,
              "Dirt in the tracks wears the windows and blocks the weep holes.",
              "Home inspectors (InterNACHI)"),
    HouseItem("mattress", "Rotate the mattresses", "cleaning", 6, 3, 6,
              "It wears more evenly.", "Manufacturers"),
)  # fmt: skip

BY_KEY = {item.key: item for item in ITEMS}
