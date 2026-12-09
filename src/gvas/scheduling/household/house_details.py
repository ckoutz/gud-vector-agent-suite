"""For each house job: how it's done, a rough Concord-area cost (materials
only, and hired), who does it (DIY, or which licensed pro), and whether the
work can disturb lead paint or asbestos in a house built before 1978.

Costs are Oma's rough 2026 estimates, not quotes."""

from __future__ import annotations

from dataclasses import dataclass

from gvas.scheduling.household.house_jobs import INSPECTED, HouseItem

ROUGH = "Rough 2026 Concord-area estimates, not quotes."
LEAD_BEFORE = 1978
LEAD_NOTE = (
    "House is pre-1978: test for lead and asbestos first (a kit or a lab), and use an "
    "EPA lead-safe (RRP) certified firm."
)
LEAD_SHORT = "Pre-1978 house: test for lead and asbestos first."
CSLB_CHECK = "https://www.cslb.ca.gov/OnlineServices/CheckLicenseII/CheckLicense.aspx"
REPORTS = (INSPECTED, "Roof report", "Sewer report", "Termite report")
DIY, EITHER, PRO = "diy", "either", "pro"


@dataclass(frozen=True)
class Trade:
    key: str
    name: str
    #: The license to look for, e.g. "CSLB C-20".
    license: str
    #: Where that license is checked.
    check: str = CSLB_CHECK


TRADES = {t.key: t for t in (
    Trade("hvac", "HVAC contractor", "CSLB C-20 (warm-air heating and AC)"),
    Trade("plumber", "Plumber", "CSLB C-36 (plumbing)"),
    Trade("sewer", "Sewer line contractor", "CSLB C-36 (plumbing) or C-42 (sanitation)"),
    Trade("roofer", "Roofer", "CSLB C-39 (roofing)"),
    Trade("electrician", "Electrician", "CSLB C-10 (electrical)"),
    Trade("glass", "Glass shop", "CSLB C-17 (glazing)"),
    Trade("general", "General contractor", "CSLB B (general building)"),
    Trade("seismic", "Seismic retrofit contractor", "CSLB B (general building)"),
    Trade("stucco", "Stucco and masonry contractor",
          "CSLB C-35 (lath and plaster) or C-29 (masonry)"),
    Trade("painter", "Painter", "CSLB C-33 (painting), plus EPA lead-safe (RRP)"),
    Trade("tree", "Tree service", "CSLB D-49 (tree service); ask for an ISA arborist"),
    Trade("pest", "Termite inspector", "Structural Pest Control Board, Branch 3",
          "https://www.pestboard.ca.gov/consumers/license_verification.shtml"),
    Trade("mold", "Mold remediation company",
          "CSLB B or C-61 for the repair; ask for IICRC mold training "
          "(California has no mold license)"),
    Trade("chimney", "Chimney sweep", "CSIA certified; repairs need CSLB C-29 (masonry)",
          "https://www.csia.org/search"),
    Trade("garage_door", "Garage door company", "CSLB C-61/D-28 (doors and gates)"),
    Trade("insulation", "Insulation contractor", "CSLB C-2 (insulation)"),
    Trade("drainage", "Drainage contractor", "CSLB C-27 (landscaping) or A (engineering)"),
    Trade("fence", "Fence contractor", "CSLB C-13 (fencing)"),
    Trade("appliance", "Appliance repair", "California BHGS service dealer registration",
          "https://search.dca.ca.gov/"),
    Trade("handyman", "Handyman", "None needed under $1,000 (labor and materials); "
          "above that, a CSLB license"),
)}  # fmt: skip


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


def _d(how: str, diy: str, hired: str, who: str, trade: str = "", lead: bool = False) -> Detail:
    return Detail(how, diy, hired, who, trade, lead)


DETAILS: dict[str, Detail] = {
    # Safety
    "co_alarms_install": _d("Buy plug-in or 10-year sealed CO alarms; put one outside each "
                            "sleeping area and one per floor; press test.",
                            "$25-50 each", "$150-300 hardwired", EITHER, "electrician"),
    "alarm_test": _d("Press and hold each alarm's test button until it sounds.",
                     "$0", "", DIY),
    "alarm_batteries": _d("Swap the batteries (most take 9V or AA); press test after.",
                          "$10-25", "", DIY),
    "smoke_replace": _d("Check the date on the back; swap in new alarms of the same type "
                        "(hardwired ones plug into the same harness).",
                        "$20-60 each", "$100-250 an alarm, hardwired", EITHER, "electrician"),
    "co_replace": _d("Check the date on the back; put new ones in the same spots.",
                     "$25-50 each", "", DIY),
    "gfci_test": _d("Press Test (power goes off), then Reset; replace any that won't trip.",
                    "$0 ($20 a new outlet)", "$150-250 an outlet", EITHER, "electrician"),
    "garage_reverse": _d("Lay a 2x4 flat under the door and close it; it should reverse. "
                         "Wave a broom through the sensor beam too.",
                         "$0", "$100-200 to adjust", EITHER, "garage_door"),
    "dryer_vent": _d("Unplug the dryer, pull it out, brush the duct from both ends with a "
                     "vent kit; swap foil duct for rigid metal.",
                     "$20-40 brush kit", "$120-200", EITHER, "handyman"),
    "extinguisher": _d("Check the needle is in the green and the pin is in; replace if "
                       "low or over 12 years old.", "$0 ($30-60 new)", "", DIY),
    "gas_shutoff": _d("Find the meter valve; zip-tie a shutoff wrench to the pipe. Only "
                      "turn it off for a gas smell or quake damage; PG&E turns it back on.",
                      "$10 wrench", "", DIY),
    "heater_straps": _d("Check two straps (top and bottom third) are tight to the studs.",
                        "$25-40 strap kit", "$150-250", EITHER, "plumber"),
    "safety_glass": _d("Look for an etched mark in a corner; if none, get a quote for "
                       "tempered glass or safety film on the low panes near doors.",
                       "$60-150 film", "$300-900 a pane", PRO, "glass", lead=True),
    # Watch list
    "roof_check": _d("A roofer walks it, resets backed-out nails, reseals flashings and "
                     "swaps broken shingles; from the ground, look for granules and gaps.",
                     "", "$300-900", PRO, "roofer"),
    "trees_roof": _d("Keep branches 6 to 10 feet off the roof; small limbs from the "
                     "ground with a pole saw, big ones by a tree service.",
                     "$40-80 pole saw", "$400-1,500", EITHER, "tree"),
    "roof_plan": _d("Get 2 or 3 written quotes for a full tear-off (no second overlay), "
                    "with permit, underlayment and flashing spelled out.",
                    "", "$18,000-35,000", PRO, "roofer", lead=True),
    "storm_leaks": _d("After the first big rain, check ceilings, the attic and around "
                      "skylights and vents for stains or drips.", "$0", "", DIY),
    "attic_rain": _d("With a flashlight, look at the roof boards and insulation for wet "
                     "spots; mark and photo any.", "$0", "", DIY),
    "sewer_clear": _d("A plumber runs a cutter through the clean-out to clear roots; ask "
                      "for a camera check after.", "", "$250-500", PRO, "sewer"),
    "sewer_replace": _d("Get 2 or 3 written quotes (pipe burst or trench) with permit and "
                        "the city's lateral inspection included.",
                        "", "$8,000-15,000 (quoted about $8,900)", PRO, "sewer"),
    "furnace_service": _d("Change the filter yourself; a tech cleans the burners, checks "
                          "the heat exchanger and tests for CO.",
                          "$15-40 filter", "$150-300 tune-up", PRO, "hvac"),
    "crawl_look": _d("From the hatch, with a light and mask: look for standing water, "
                     "wet wood, droppings and fallen insulation.",
                     "$0", "$150-400 inspection", EITHER, "general"),
    "seismic_bracing": _d("A contractor bolts the sill to the foundation and braces the "
                          "cripple walls; Earthquake Brace + Bolt may pay up to $3,000.",
                          "", "$4,000-8,000", PRO, "seismic", lead=True),
    "crawl_debris": _d("Bag and remove the wood debris and any fungus-damaged scraps; "
                       "wear a mask and gloves.", "$20-40 bags and mask",
                       "$300-800", EITHER, "pest"),
    "drainage": _d("Make sure the soil slopes away and downspouts end 3 or more feet out; "
                   "add extensions or splash blocks.",
                   "$15-30 a downspout", "$1,500-6,000 for a drain", EITHER, "drainage"),
    "termite": _d("Book a licensed inspector; ask for the report with a section 1 and 2 "
                  "list.", "", "$150-300", PRO, "pest"),
    "tub_drain": _d("A plumber replaces the corroded drain and overflow from the access "
                    "panel, or by opening the wall if there isn't one.",
                    "$40-80 parts", "$300-900", PRO, "plumber", lead=True),
    "bath_window": _d("Scrape out rot, fill with epoxy wood filler, prime and paint; or "
                      "replace the sill if it's soft.",
                      "$40-80", "$300-900", EITHER, "general", lead=True),
    "closet_mold": _d("Find and fix the moisture first; small areas: scrub with "
                      "detergent, dry and repaint; larger ones go to a pro.",
                      "$20-40", "$500-2,500", EITHER, "mold", lead=True),
    "hall_floor": _d("Open the floor, sister or replace soft joists and subfloor, and fix "
                     "the leak behind it.", "", "$1,500-5,000", PRO, "general", lead=True),
    "recaulk": _d("Cut out old caulk, clean and dry, run new silicone tub caulk and let it "
                  "cure a day.", "$15-30", "$150-350", EITHER, "handyman"),
    "under_sinks": _d("Open each cabinet with a flashlight; feel the pipes and the floor "
                      "of the cabinet for damp.", "$0", "", DIY),
    "stains_back": _d("Check the ceilings and closet corners that stained before; photo "
                      "them to compare.", "$0", "", DIY),
    "walk_around": _d("Walk the outside: cracks in stucco, gaps at pipes, wood touching "
                      "soil, gutters, the crawl vents.", "$0", "", DIY),
    "stucco_patch": _d("Small cracks: patch with exterior stucco patch; repoint loose "
                       "brick mortar. Bigger areas go to a plasterer.",
                       "$30-60", "$500-2,500", EITHER, "stucco", lead=True),
    "exterior_paint": _d("Scrape, prime and paint the trim and wood; a full repaint "
                         "goes to a painter.", "$150-400 trim only",
                         "$6,000-12,000 whole house", EITHER, "painter", lead=True),
    "plants_off": _d("Cut plants back 1 to 2 feet off the walls and keep mulch below the "
                     "siding.", "$0", "$200-500", DIY, "handyman"),
    "chimney": _d("A certified sweep inspects (ask for a Level 2 with camera) before any "
                  "fire.", "", "$250-500", PRO, "chimney"),
    # Systems
    "hvac_filter": _d("Turn the system off, slide out the filter, put in the same size "
                      "with the arrow toward the furnace.", "$15-40", "", DIY),
    "ac_service": _d("Hose the outdoor coil gently and clear 2 feet around it; a tech "
                     "checks the charge and electrical.",
                     "$0", "$120-250 tune-up", EITHER, "hvac"),
    "ac_drain": _d("Pour a cup of vinegar into the condensate line's access tee.",
                   "$2", "", DIY),
    "heater_flush": _d("Gas to pilot, hose on the drain valve, drain a few gallons until "
                       "clear, close and refill.", "$0 (hose)", "$100-200", EITHER, "plumber"),
    "heater_anode": _d("A plumber pulls and checks the rod; replace if it's under 1/2 "
                       "inch or showing steel.", "$30-60 rod", "$200-400", PRO, "plumber"),
    "heater_replace": _d("Get quotes for a like-for-like gas heater with permit, straps "
                         "and expansion tank.", "", "$2,500-4,500", PRO, "plumber"),
    "garage_lube": _d("Spray garage door lube on the rollers, hinges and springs; wipe "
                      "off the extra.", "$10", "", DIY),
    "sprinkler_spring": _d("Turn the controller back on, run each zone, fix broken heads.",
                           "$5-20 a head", "", DIY),
    "sprinkler_fall": _d("Cut the run times or set the controller to rain mode.", "$0", "", DIY),
    # Outside
    "gutters": _d("From a ladder, scoop the gutters and flush the downspouts with a hose.",
                  "$0", "$150-300", EITHER, "handyman"),
    "fences": _d("Look for leaning posts, loose boards and rot at the ground; tighten "
                 "hinges and latches.", "$20-60", "$300-1,500 a repair", EITHER, "fence"),
    "window_seals": _d("Check weatherstrip and caulk on windows and doors; replace "
                       "what's cracked.", "$20-50", "$200-600", EITHER, "handyman",
                       lead=True),
    # Older house
    "electrical": _d("An electrician checks the panel, grounding and outlets, and flags "
                     "any old brands or ungrounded runs.", "", "$200-500", PRO, "electrician"),
    "old_pipes": _d("Look at exposed pipes under sinks and in the crawl space: grey "
                    "threaded pipe is galvanized; check for rust and drips.",
                    "$0", "$200-400 inspection; $6,000-15,000 to repipe",
                    EITHER, "plumber", lead=True),
    "attic_insulation": _d("Look for thin or missing insulation and blocked vents; old "
                           "grey-brown pebbly vermiculite needs an asbestos test first.",
                           "$0 to look", "$2,000-5,000 to add", EITHER, "insulation",
                           lead=True),
    # Cleaning
    "range_hood": _d("Soak the metal filter in hot water with degreaser, rinse, dry.",
                     "$0", "", DIY),
    "dishwasher_filter": _d("Twist out the filter at the bottom, rinse it, put it back.",
                            "$0", "", DIY),
    "disposal": _d("Grind ice and a little baking soda, then citrus peel, with cold "
                   "water running.", "$0", "", DIY),
    "washer_clean": _d("Run the clean or hot cycle empty with washer cleaner; wipe the "
                       "door seal.", "$5", "", DIY),
    "fridge_coils": _d("Unplug, take off the bottom grille, vacuum the coils with a "
                       "brush.", "$0-10 brush", "", DIY),
    "fridge_filter": _d("Twist out the old filter, put in the same model, run 2 gallons "
                        "through.", "$30-60", "", DIY),
    "fridge_seals": _d("Shut a dollar bill in the door; if it slides out easily, clean "
                       "or replace the gasket.", "$0 ($50-120 gasket)",
                       "$150-300", EITHER, "appliance"),
    "oven_clean": _d("Run self-clean with the window open, or baking soda paste "
                     "overnight.", "$0-10", "", DIY),
    "shower_heads": _d("Tie a bag of vinegar over the head overnight; scrub and run.",
                       "$2", "", DIY),
    "drains_flush": _d("Pour a kettle of hot water down each drain, with baking soda "
                       "first if slow.", "$0", "", DIY),
    "bath_fans": _d("Power off, pull the cover, wash it, vacuum the fan.", "$0", "", DIY),
    "window_tracks": _d("Vacuum the tracks, wipe, clear the weep holes; hose the screens.",
                        "$0", "", DIY),
    "mattress": _d("Turn it head to foot.", "$0", "", DIY),
}  # fmt: skip


def detail(item: HouseItem) -> Detail:
    return DETAILS[item.key]


def from_report(item: HouseItem) -> bool:
    """It came from the Jan 2025 inspection, roof, termite or sewer report."""

    return item.source in REPORTS


def trade_of(item: HouseItem) -> Trade | None:
    d = DETAILS[item.key]
    return TRADES[d.trade] if d.trade else None


def who_says(item: HouseItem) -> str:
    d, trade = DETAILS[item.key], trade_of(item)
    if d.who == DIY or trade is None:
        return "DIY"
    pro = f"{trade.name} ({trade.license})"
    return f"Pro: {pro}" if d.who == PRO else f"DIY, or a pro: {pro}"


def cost_says(item: HouseItem) -> str:
    d = DETAILS[item.key]
    parts = ([f"materials {d.diy}"] if d.diy else []) + ([f"hired {d.hired}"] if d.hired else [])
    return "; ".join(parts)


def lead_flag(item: HouseItem, built: int | None) -> bool:
    return DETAILS[item.key].lead and (built is None or built < LEAD_BEFORE)


def line(item: HouseItem, built: int | None) -> str:
    """One compact line for the weekly text and Due soon, e.g. "Pro (HVAC
    contractor), hired $150-300; filter $15-40 DIY"."""

    d, trade = DETAILS[item.key], trade_of(item)
    if d.who == DIY or trade is None:
        said = f"DIY, {d.diy}" if d.diy and d.diy != "$0" else "DIY, no cost"
    elif d.who == PRO:
        said = f"Pro ({trade.name}), {d.hired}"
        if d.diy:
            said += f"; DIY {d.diy}"
    else:
        said = f"DIY {d.diy}" + (f", or hired {d.hired}" if d.hired else "")
    return said + (f". {LEAD_SHORT}" if lead_flag(item, built) else "")
