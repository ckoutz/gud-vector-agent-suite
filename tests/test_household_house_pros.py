import json
from datetime import date, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import ChangeHouseProfile, MomBotReadTools
from gvas.config import OpenAISettings
from gvas.infrastructure.house_pros import OpenAIProFinder
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.house import HouseholdHouse, HouseProfile, week_text
from gvas.scheduling.household.house_details import (
    DIY,
    LEAD_SHORT,
    TRADES,
    Trade,
    detail,
    from_report,
    line,
)
from gvas.scheduling.household.house_jobs import FIX
from gvas.scheduling.household.house_list import STARTER
from gvas.scheduling.household.house_pros import (
    RELIABILITY,
    HouseholdHousePros,
    Pro,
    clean_pros,
    draft,
    pros_sms,
    pros_text,
)
from gvas.scheduling.household.reminders import HouseholdReminders
from gvas.scheduling.household.screen import HouseholdScreen
from house_list_fake import BY_KEY, FAKE, keep_fake_list
from scheduling_fixtures import Clock
from test_household_house import _at
from test_household_reminders import _household

CAMS = HouseProfile(zip="12345", city="Springfield", state="CA", kind="2-story colonial",
                    built=1950, basement=False, garage="1-car garage",
                    appliances=("central AC", "gas water heater"),
                    saved=True)  # fmt: skip


class Finder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, trade: Trade, near: str, city: str = "") -> list[Pro]:
        self.calls.append((trade.key, near))
        return [
            Pro("Diablo Plumbing", "https://diablo.example", "925-555-0100", "Lic. #123456",
                "C-36 license shown on its site; based in Springfield"),
            Pro("Bad Link Co", "javascript:alert(1)", "", "none", ""),
            Pro("diablo plumbing", "", "", "", "duplicate"),
            Pro("Third", "", "", "", ""), Pro("Fourth", "", "", "", ""),
        ]  # fmt: skip


def test_every_job_has_how_cost_and_who() -> None:
    assert not any(from_report(i) for i in STARTER.items)
    for item in (*STARTER.items, *FAKE.items):
        d = detail(item)
        assert d.how and (d.diy or d.hired) and d.who in ("diy", "either", "pro")
        assert d.who == DIY or d.trade in TRADES
    # Each one-time fix from the reports can be marked Fixed.
    fixes = [i.key for i in FAKE.items if from_report(i) and i.kind == FIX]
    assert {"tub_drain", "sewer_replace", "roof_plan", "co_alarms_install"} <= set(fixes)
    assert not from_report(BY_KEY["hvac_filter"])
    assert line(BY_KEY["furnace_service"], 1950).startswith("Pro (HVAC contractor), $150-300")
    assert LEAD_SHORT in line(BY_KEY["exterior_paint"], 1950)
    assert LEAD_SHORT not in line(BY_KEY["exterior_paint"], 1990)
    assert line(BY_KEY["alarm_test"], 1950) == "DIY, no cost"


def test_the_weekly_text_is_one_line_a_job_with_more_and_pros() -> None:
    today = date(2026, 12, 12)

    class J:
        def __init__(self, key: str) -> None:
            self.item, self.key, self.name = BY_KEY[key], key, BY_KEY[key].name

    text = week_text([J("hvac_filter"), J("furnace_service")], [], first=False)  # type: ignore[list-item]
    lines = text.splitlines()
    assert lines[1] == "1. Change the furnace and AC filter. DIY, $15-40"
    assert lines[2].startswith("2. Furnace service. Pro (HVAC contractor)")
    assert '"more 1" for why and how' in text and '"pros 2"' in text
    assert BY_KEY["furnace_service"].reason not in text
    assert today


def test_found_pros_are_cleaned_and_the_reply_is_honest() -> None:
    pros = clean_pros([p.__dict__ for p in [
        Pro("A", "Official website ([a.example](https://a.example/contact?utm_source=openai))",
            license="CSLB 1012345",
            why="Based in Springfield. ([a.example](https://a.example/))"),
        Pro("B", "ftp://b"),
    ]])  # fmt: skip
    assert pros[0].license == "1012345" and pros[1].website == ""
    assert pros[0].website == "https://a.example/contact" and pros[0].why == "Based in Springfield."
    item = BY_KEY["tub_drain"]
    from gvas.scheduling.household.house_pros import ProList

    text = pros_text(item, ProList(TRADES["plumber"], CAMS.near, date(2026, 12, 9), pros), CAMS)
    assert RELIABILITY in text and "cslb.ca.gov" in text and "C-36" in text
    assert "written, itemized quote" in text and "lead-safe (RRP)" in text
    assert "I won't send it" in text and text.endswith("Thanks, Cameron")
    longest = tuple(Pro("N" * 80, "https://x.example/" + "p" * 150, "9" * 30, "12345678", "w" * 160)
                    for _ in range(3))  # fmt: skip
    sms = pros_sms(BY_KEY["exterior_paint"], ProList(TRADES["painter"], CAMS.near,
                   date(2026, 12, 9), longest), CAMS)  # fmt: skip
    assert len(sms) < 640 and "lead-safe (RRP)" in sms and "9" * 30 in sms
    pest = pros_sms(BY_KEY["termite"],
                    ProList(TRADES["pest"], CAMS.near, date(2026, 12, 9), ()), CAMS)  # fmt: skip
    assert "pestboard.ca.gov" in pest and "Branch 3" in pest
    assert "Springfield, CA 12345" in draft(item, CAMS) and "2-story colonial" in draft(item, CAMS)


@pytest.mark.asyncio
async def test_profile_fixed_button_and_pros_on_the_house_page(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(_at(9))
    business_id, _ids = await _household(factory, clock)
    await keep_fake_list(factory, business_id)
    house = HouseholdHouse(factory, clock=clock)
    finder = Finder()
    pros = HouseholdHousePros(factory, finder, clock=clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            screen=HouseholdScreen(factory, clock=clock),
            reminders=HouseholdReminders(factory, clock=clock), house=house, pros=pros,
        )
    )  # fmt: skip
    key = {"Authorization": f"Bearer {issued.token}"}
    url = "/v1/household/display/house"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        body = (await api.get(url, headers=key)).json()
        assert body["profile"]["saved"] is False and body["profile"]["built"] == 1950
        tub = next(j for j in body["jobs"] if j["key"] == "tub_drain")
        assert tub["report"] and tub["one_time_fix"] and tub["trade"] == "plumber"
        assert tub["lead"] and tub["who"].startswith("Pro: Plumber (CSLB C-36")
        filt = next(j for j in body["jobs"] if j["key"] == "hvac_filter")
        assert filt["trade"] == "" and filt["draft"] == "" and filt["who"] == "DIY"

        saved_body = {
            "zip": "12345", "kind": "2-story colonial", "built": 1950, "basement": False,
            "garage": "1-car garage", "appliances": ["central AC", " gas  range ", ""],
            "diy": "some", "costs": "both",
        }  # fmt: skip
        saved = await api.put(url + "/profile", headers=key, json=saved_body)
        assert saved.status_code == 200
        profile = saved.json()["profile"]
        assert profile["saved"] and profile["appliances"] == ["central AC", "gas range"]
        await house.set_profile(business_id, city="Springfield", state="CA")
        bad = await api.put(url + "/profile", headers=key, json={"built": 3000})
        assert bad.status_code == 422

        # Fixed, with no date known; and back to not yet.
        done = await api.put(url + "/sewer_replace", headers=key, json={"fixed": True})
        jobs = {j["key"]: j for j in done.json()["jobs"]}
        assert jobs["sewer_replace"]["fixed"] is True and jobs["sewer_replace"]["state"] == "fixed"
        assert jobs["sewer_replace"]["last_done"] is None and not jobs["sewer_clear"]["on"]
        undone = await api.put(url + "/sewer_replace", headers=key, json={"fixed": False})
        jobs = {j["key"]: j for j in undone.json()["jobs"]}
        assert jobs["sewer_replace"]["fixed"] is False and jobs["sewer_clear"]["on"]
        assert (await api.put(url + "/hvac_filter", headers=key, json={"fixed": True})
                ).status_code == 422  # fmt: skip

        found = await api.post(url + "/tub_drain/pros", headers=key)
        assert found.status_code == 200
        plumber = found.json()["pros"]["plumber"]
        assert [p["name"] for p in plumber["pros"]] == ["Diablo Plumbing", "Bad Link Co", "Third"]
        assert plumber["pros"][0]["license"] == "123456" and plumber["pros"][1]["website"] == ""
        assert plumber["near"] == "Springfield, CA 12345"
        # Kept: the same trade from another job, or asked again the same day, doesn't search.
        await api.post(url + "/heater_anode/pros", headers=key)
        await api.post(url + "/tub_drain/pros?again=true", headers=key)
        assert len(finder.calls) == 1
        clock.advance(timedelta(days=2))
        await api.post(url + "/tub_drain/pros?again=true", headers=key)
        assert len(finder.calls) == 2
        diy = await api.post(url + "/hvac_filter/pros", headers=key)
        assert diy.status_code == 422 and "DIY" in diy.json()["detail"]
        # Names found for another zip aren't shown once the house moves.
        moved = {**saved_body, "zip": "94520"}
        assert (await api.put(url + "/profile", headers=key, json=moved)).json()["pros"] == {}
        await api.put(url + "/profile", headers=key, json=saved_body)

    business = type("B", (), {"business_id": business_id})()
    tools = MomBotReadTools(factory, now=clock, pros=finder)
    read = await tools.run(business, "house_pros", {"job": "roof_check", "again": False})
    assert "Roofer" in read["text"] and "Names to check" in read["text"]
    assert len(read["text"]) < 640 and "I won't send it" not in read["text"]
    assert read["draft"].startswith("Hi, I'm looking for a quote")
    assert finder.calls[-1] == ("roofer", "Springfield, CA 12345")
    shown = await tools.run(business, "house", {"search": "tub drain"})
    assert "2-story colonial" in shown["house"]
    assert shown["jobs"][0]["who"].startswith("Pro") and shown["jobs"][0]["lead"]

    change = ChangeHouseProfile(HouseholdReminders(factory, clock=clock), house)
    plan = await change.prepare(business, {"zip": None, "kind": None, "built": None,
                                           "basement": None, "garage": None,
                                           "appliances": ["central AC", "new water heater"],
                                           "diy": "handy", "costs": None})  # fmt: skip
    said, before = await change.apply_now(business, plan.arguments)
    after = await house.profile(business_id)
    assert after.diy == "handy" and after.appliances == ("central AC", "new water heater")
    assert after.zip == "12345"
    # An appliance clipped at a space still undoes at once.
    _, clipped = await change.apply_now(business, {"appliances": ["central AC", "a" * 39 + " b"]})
    assert "back" in await change.undo(business, clipped)
    assert (await house.profile(business_id)).appliances == ("central AC", "new water heater")
    # A later House page save of another field survives the text's undo.
    await house.set_profile(business_id, garage="2-car garage")
    await change.undo(business, before)
    back = await house.profile(business_id)
    assert back.appliances == ("central AC", "gas range") and back.diy == "some"
    assert back.garage == "2-car garage"
    # Undo leaves a field alone that was changed again since.
    _, again = await change.apply_now(business, {"diy": "handy"})
    await house.set_profile(business_id, diy="none")
    assert "left them" in await change.undo(business, again)
    assert (await house.profile(business_id)).diy == "none"


@pytest.mark.asyncio
async def test_pros_by_text_for_a_job_not_on_the_house_list(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(_at(9))
    business_id, _ids = await _household(factory, clock)
    await keep_fake_list(factory, business_id)
    await HouseholdHouse(factory, clock=clock).set_profile(
        business_id, zip="12345", city="Springfield", state="CA", built=1950
    )
    finder = Finder()
    tools = MomBotReadTools(factory, now=clock, pros=finder)
    business = type("B", (), {"business_id": business_id})()

    asked = {"job": "", "trade": "plumber", "what": "kitchen sink clog", "again": False}
    read = await tools.run(business, "house_pros", asked)
    assert read["text"].startswith('Plumbers near 12345 for "Kitchen sink clog":')
    assert "1. Diablo Plumbing" in read["text"] and "Names to check" in read["text"]
    assert len(read["text"]) < 640 and "RRP" not in read["text"]
    assert read["draft"].startswith("Hi, I'm looking for a quote: kitchen sink clog at our")
    assert finder.calls == [("plumber", "Springfield, CA 12345")]
    long = "replace the kitchen faucet and the shutoff valves under the sink, " * 2 + "no Sundays"
    said = await tools.run(business, "house_pros", {**asked, "what": long})
    assert said["draft"].count("no Sundays") == 1
    # The same trade's names are kept, as for a house job.
    await tools.run(business, "house_pros", {"job": "tub_drain", "again": False})
    assert len(finder.calls) == 1

    # Painting an old house asks for lead-safe work.
    paint = await tools.run(
        business, "house_pros", {"job": "", "trade": "painter", "what": "", "again": False}
    )
    assert paint["text"].startswith('Painters near 12345 for "Painter work":')
    assert "lead-safe (RRP)" in paint["text"] and "RRP" in paint["draft"]

    # So does other work that disturbs old paint, whatever the trade.
    frames = {"job": "", "trade": "glass", "what": "replace the old window frames"}
    assert "RRP" in (await tools.run(business, "house_pros", frames))["draft"]
    door = {"job": "", "trade": "handyman", "what": "strip the old coating off the porch door"}
    assert "RRP" in (await tools.run(business, "house_pros", door))["draft"]
    lights = {"job": "", "trade": "electrician", "what": "install LED strip lighting"}
    assert "RRP" not in (await tools.run(business, "house_pros", lights))["draft"]

    # A house job key still wins; with neither, she's told what to give.
    listed = await tools.run(
        business, "house_pros", {"job": "roof_check", "trade": "plumber", "what": "x"}
    )
    assert "Roofer" in listed["text"]
    nothing = await tools.run(business, "house_pros", {"job": "", "trade": "wizard"})
    assert "give the `trade` and `what`" in nothing["error"]


@pytest.mark.asyncio
async def test_the_finder_reads_the_web_search_answer() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        answer = {"pros": [{"name": "Diablo Plumbing", "website": "https://d.example",
                            "phone": "", "license": "123456", "why": "C-36 shown"}]}  # fmt: skip
        return httpx.Response(200, json={"output": [
            {"type": "web_search_call", "status": "completed"},
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(answer)}]},
        ]})  # fmt: skip

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        finder = OpenAIProFinder(OpenAISettings(api_key="k"), client)
        [pro] = await finder(TRADES["plumber"], "Springfield, CA 12345", "Springfield")
        await finder(TRADES["plumber"], "12345")
    assert pro.name == "Diablo Plumbing" and pro.license == "123456"
    assert seen[0]["tools"][0]["type"] == "web_search"
    assert "Springfield, CA 12345" in seen[0]["input"][0]["content"]
    assert seen[0]["tools"][0]["user_location"]["city"] == "Springfield"
    assert "based in Springfield" in seen[0]["input"][0]["content"]
    assert "city" not in seen[1]["tools"][0]["user_location"]
    assert "based in town" in seen[1]["input"][0]["content"]
