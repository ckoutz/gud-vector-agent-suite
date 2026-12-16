"""Oma's list of house jobs for Cam and Emily's house (Concord, built about
1950): typical intervals with a one-line reason and where the guidance comes
from, plus a watch list from the January 2025 pre-purchase inspection, roof,
termite and sewer reports. General guidance, not professional advice; every
interval can be changed and any job turned off."""

from __future__ import annotations

from dataclasses import dataclass

CAVEAT = "General guidance, not professional advice. When in doubt, ask a licensed pro."
OLD_HOUSE_NOTE = (
    "A house built around 1950 may have lead in old paint and asbestos in some materials "
    "(ceiling texture, old flooring, pipe and duct wrap). Have them tested before sanding, "
    "scraping or tearing anything out."
)
SELLER = "per the seller's list in Jan 2025, confirm"

#: Picked first: safety, then the inspection's watch list, then jobs in season,
#: then the rest; cleaning only fills in.
GROUPS = ("safety", "watch", "systems", "outside", "older", "cleaning")
GROUP_NAMES = {
    "safety": "Safety",
    "watch": "Watch list (Jan 2025 inspection)",
    "systems": "Heating, water and appliances",
    "outside": "Outside",
    "older": "Older house (built about 1950)",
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


INSPECTED = "Jan 2025 inspection"
_I = "Since the Jan 2025 inspection, "
SPRING, FALL, WINTER = (3, 4, 5), (9, 10, 11), (12, 1, 2)

ITEMS: tuple[HouseItem, ...] = (
    # Safety
    HouseItem("co_alarms_install", "Put in carbon monoxide alarms", "safety", 3, 3, 3,
              "The inspector found no CO alarms, and the furnace and water heater burn gas. "
              "California requires them near bedrooms and on each floor.",
              INSPECTED, FIX, ask=_I + "were CO alarms put in? When, and by whom?"),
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
    HouseItem("safety_glass", "Ask a glass shop about the living and family room windows",
              "safety", 6, 6, 6,
              "The glass isn't marked as safety glass (common in older houses); safety film "
              "or tempered glass helps, mostly near doors and low down.", INSPECTED, FIX,
              ask=_I + "was anything done about the living and family room window glass?"),
    # Watch list
    HouseItem("roof_check", "Roof check and repairs", "watch", 12, 12, 12,
              "Jan 2025 roof report: a 2010 overlay about 20 years old, heavy granule loss, "
              "nails backing out, loose flashings; a few more years with repairs.",
              "Roof report", season=FALL,
              ask=_I + "was the roof repaired (nails, flashings)? When, and by whom?"),
    HouseItem("trees_roof", "Trim the trees back from the roof", "watch", 12, 12, 12,
              "The roof report says the trees are too close; branches scrape shingles and "
              "drop debris.", "Roof report",
              ask=_I + "were the trees trimmed back from the roof? When, and by whom?"),
    HouseItem("roof_plan", "Plan the roof replacement", "watch", 6, 6, 6,
              "The roof has a few years left; getting quotes early avoids a rush after a leak.",
              "Roof report", FIX, ask=_I + "was the roof replaced, or quoted? When, and by whom?"),
    HouseItem("storm_leaks", "Check for roof leaks after the first big storms", "watch",
              12, 12, 12,
              "Look at ceilings and in the attic once the first heavy rain has passed.",
              "Roof report", season=(11, 12, 1)),
    HouseItem("attic_rain", "Look in the attic after heavy rain", "watch", 12, 12, 12,
              "The inspector saw signs of past leaks above the front of the house.",
              INSPECTED, season=WINTER),
    HouseItem("sewer_clear", "Have the sewer line cleared of roots", "watch", 12, 6, 12,
              "The camera found a clay line with roots every 2 to 3 feet, at end of life; "
              "clearing buys time. No wipes or grease down any drain.", "Sewer report",
              ask=_I + "was the sewer line cleaned or replaced? When, and by whom?"),
    HouseItem("sewer_replace", "Replace the sewer lateral", "watch", 6, 6, 6,
              "Quoted around $8,900 in Jan 2025; the clay line is at end of life.",
              "Sewer report", FIX, ask=_I + "was the sewer lateral replaced?",
              ends=("sewer_clear",)),
    HouseItem("furnace_service", "Furnace service", "watch", 12, 12, 12,
              "The burners were short cycling at the inspection; a yearly service also checks "
              "for gas leaks and CO.", INSPECTED, season=FALL,
              ask=_I + "was the furnace serviced? When, and by whom?"),
    HouseItem("crawl_look", "Look in the crawl space (or have a pro)", "watch", 12, 12, 12,
              "Damp soil and water-stained framing in Jan 2025: check for moisture, keep the "
              "vents clear.", INSPECTED, season=WINTER,
              ask=_I + "has anyone been in the crawl space? When, and who?"),
    HouseItem("seismic_bracing", "Seismic bracing for the floor supports", "watch", 6, 6, 6,
              "The floor supports in the crawl space are poorly connected, an earthquake risk.",
              INSPECTED, FIX, ask=_I + "was seismic bracing done? When, and by whom?"),
    HouseItem("crawl_debris", "Clear the fungus-infected wood debris from the crawl space",
              "watch", 3, 3, 3,
              "Wood on damp soil feeds fungus and termites.", "Termite report", FIX,
              ask=_I + "was the wood debris cleared from the crawl space? When, and by whom?"),
    HouseItem("drainage", "Check the drainage away from the house", "watch", 12, 12, 12,
              "Before the rains: downspouts and soil should carry water away from the "
              "foundation, so the crawl space stays drier.", INSPECTED, season=(10, 11),
              ask="When were the downspouts and drainage last checked?"),
    HouseItem("termite", "Termite inspection", "watch", 24, 12, 36,
              "The Jan 2025 report found old, inactive subterranean termite signs.",
              "Termite report", ask=_I + "was there a termite inspection or treatment? When, "
              "and by whom?"),
    HouseItem("tub_drain", "Fix the primary tub drain leak and corrosion", "watch", 3, 3, 3,
              "A slow leak under a tub rots the floor framing.", INSPECTED, FIX,
              ask=_I + "was the primary tub drain leak fixed? When, and by whom?"),
    HouseItem("bath_window", "Repair the primary bath window sill", "watch", 3, 3, 3,
              "It showed water damage in Jan 2025.", INSPECTED, FIX,
              ask=_I + "was the primary bath window sill repaired? When, and by whom?"),
    HouseItem("closet_mold", "Deal with the growth on the primary closet ceiling", "watch",
              3, 3, 3,
              "Mold-like growth means moisture; find the source before painting over it.",
              INSPECTED, FIX,
              ask=_I + "was the primary closet ceiling dealt with? When, and by whom?"),
    HouseItem("hall_floor", "Repair the hall bath floor framing", "watch", 3, 3, 3,
              "The framing under the hall bath floor was damaged.", INSPECTED, FIX,
              ask=_I + "was the hall bath floor framing repaired? When, and by whom?"),
    HouseItem("recaulk", "Recaulk and reseal the tubs, showers and tub spouts", "watch",
              12, 12, 12,
              "The hall tub spout was unsealed in Jan 2025; fresh caulk keeps water out of "
              "the walls.", INSPECTED,
              ask="When were the tubs, showers and tub spouts last recaulked?"),
    HouseItem("under_sinks", "Check under the sinks for drips", "watch", 3, 1, 6,
              "Catch a slow leak before it damages the cabinet or floor.", INSPECTED),
    HouseItem("stains_back", "Look for returning stains or mold", "watch", 3, 3, 6,
              "Closet ceiling, bath window and around the tubs, where the inspector found "
              "moisture.", INSPECTED),
    HouseItem("walk_around", "Walk around the outside of the house", "watch", 12, 12, 12,
              "Look for new stucco cracks, missing brick mortar, weathered wood and plants "
              "touching the walls.", INSPECTED, season=(9, 10)),
    HouseItem("stucco_patch", "Patch the stucco and the front brick mortar", "watch", 6, 6, 6,
              "Cracked stucco and mortar voids at the front let water in.", INSPECTED, FIX,
              ask=_I + "were the stucco cracks and front brick mortar patched? When, and by "
              "whom?"),
    HouseItem("exterior_paint", "Paint or seal the exterior wood", "watch", 60, 36, 84,
              "The exterior wood was weathered in Jan 2025; paint keeps it from rotting. "
              "Test old paint for lead before sanding.", INSPECTED,
              ask=_I + "was the exterior wood painted or sealed? When, and by whom?"),
    HouseItem("plants_off", "Trim plants back from the walls", "watch", 6, 6, 6,
              "Plants touching the house hold moisture and give termites a path in.",
              INSPECTED),
    HouseItem("chimney", "Chimney sweep inspection", "watch", 12, 12, 12,
              "Capped and considered unusable until a chimney sweep inspects it; don't use "
              "the fireplace before that.", INSPECTED, on=False),
    # Heating, water and appliances
    HouseItem("hvac_filter", "Change the furnace and AC filter", "systems", 3, 1, 3,
              "A clogged filter strains the system; change it sooner after smoky days.",
              "Energy.gov"),
    HouseItem("ac_service", "AC service", "systems", 12, 12, 12,
              "Before Concord's summer heat.", "Energy.gov", season=SPRING,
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
              ask="When was the water heater put in?",
              hint="about 3 years old in early 2025, " + SELLER),
    HouseItem("garage_lube", "Lube the garage door", "systems", 6, 6, 6,
              "Rollers, hinges and springs, twice a year; it keeps the opener from straining.",
              "Manufacturers"),
    HouseItem("sprinkler_spring", "Sprinklers: check heads and set the summer schedule",
              "systems", 12, 12, 12, "Fix leaks and broken heads before the dry season.",
              "EBMUD and CCWD", season=(3, 4),
              ask="When were the sprinklers last checked?",
              hint="front and rear system redone, " + SELLER),
    HouseItem("sprinkler_fall", "Sprinklers: turn them down for the rainy season", "systems",
              12, 12, 12, "No need to water when it rains; it saves water and money.",
              "EBMUD and CCWD", season=(10, 11)),
    # Outside
    HouseItem("gutters", "Clean the gutters and downspouts", "outside", 6, 6, 6,
              "Twice a year; the fall clean before the rains is the important one.",
              "Home inspectors (InterNACHI)", season=(3, 4, 10, 11),
              ask="When were the gutters last cleaned?"),
    HouseItem("fences", "Check the fences and gates", "outside", 12, 12, 12,
              "Loose posts and boards are cheap to fix early.", "Home inspectors (InterNACHI)",
              ask="When were the fences and gates last checked or fixed?",
              hint="side fences replaced about 5 years before 2025, " + SELLER),
    HouseItem("window_seals", "Check the window and door seals", "outside", 12, 12, 12,
              "Keeps drafts and winter rain out.", "Energy.gov", season=(9, 10)),
    # Older house
    HouseItem("electrical", "Electrical panel and outlets check", "older", 60, 36, 60,
              "Older wiring can overheat; look for warm, loose or buzzing outlets.",
              "ESFI", ask="When did an electrician last look at the panel and outlets?",
              hint="the seller's list mentions electrical upgrade work in Jan 2025; confirm "
              "what and when"),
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
              "Ice and a little dish soap; no grease, with the old sewer line.",
              "Manufacturers", hint="new in 2024, " + SELLER),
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
