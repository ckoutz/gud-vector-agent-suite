import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.screen import BoardLayout, HouseholdScreen, Sticker
from scheduling_fixtures import Clock
from test_household_calendar import household

WEEK = {"start": "2026-10-25", "end": "2026-11-01"}
PATH = "/v1/household/display/board/layout"


@pytest.mark.asyncio
async def test_moved_cards_keep_their_spot_on_every_screen_of_the_household(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, _ = await household(factory, clock)
    other_id, _ = await household(factory, clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    kitchen = await links.issue(business_id, "Kitchen")
    hall = await links.issue(business_id, "Hall")
    theirs = await links.issue(other_id, "Theirs")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            screen=HouseholdScreen(factory, clock=clock),
        )
    )  # fmt: skip

    def key(issued) -> dict[str, str]:  # type: ignore[no-untyped-def]
        return {"Authorization": f"Bearer {issued.token}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        assert (await api.put(PATH, json={"boxes": {}})).status_code == 401
        first = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert first.json()["layout"] == {"boxes": {}, "order": [], "stickers": {}, "removed": {}}

        boxes = {"s-abc-0": [0.1, 0.2, 0.3, 0.3], "c-1f2e": [0.95, -0.2, 0.2, 0.4]}
        saved = await api.put(PATH, json={"boxes": boxes}, headers=key(kitchen))
        assert saved.status_code == 200 and saved.headers["cache-control"] == "no-store"
        # Spots stay on the board: a card past the edge is pulled back in.
        assert saved.json()["boxes"] == {
            "s-abc-0": [0.1, 0.2, 0.3, 0.3],
            "c-1f2e": [0.8, 0.0, 0.2, 0.4],
        }

        hall_view = await api.get("/v1/household/display", params=WEEK, headers=key(hall))
        assert hall_view.json()["layout"] == saved.json()
        their_view = await api.get("/v1/household/display", params=WEEK, headers=key(theirs))
        assert their_view.json()["layout"] == {
            "boxes": {},
            "order": [],
            "stickers": {},
            "removed": {},
        }

        for bad in (
            {"boxes": {"<script>": [0, 0, 0.1, 0.1]}},
            {"boxes": {"s-x": [0, 0, 0.1]}},
            {"boxes": {f"c-{i}": [0, 0, 0.1, 0.1] for i in range(61)}},
            {"boxes": {}, "extra": 1},
            {"boxes": {}, "order": ["<script>"]},
            {"boxes": {}, "order": [f"c-{i}" for i in range(61)]},
        ):
            assert (await api.put(PATH, json=bad, headers=key(hall))).status_code == 422
        again = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert again.json()["layout"] == saved.json()

        # Saving leaves out a key: that item goes back to its automatic spot.
        await api.put(PATH, json={"boxes": {"s-abc-0": [0, 0, 0.5, 0.5]}}, headers=key(hall))
        last = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert last.json()["layout"] == {
            "boxes": {"s-abc-0": [0.0, 0.0, 0.5, 0.5]},
            "order": [],
            "stickers": {},
            "removed": {},
        }

        # Tapped to the front: the stacking is kept for every screen, a repeat counting once.
        order = ["c-1f2e", "s-abc-0", "c-1f2e"]
        await api.put(PATH, json={"boxes": {}, "order": order}, headers=key(kitchen))
        stacked = await api.get("/v1/household/display", params=WEEK, headers=key(hall))
        assert stacked.json()["layout"] == {
            "boxes": {},
            "order": ["s-abc-0", "c-1f2e"],
            "stickers": {},
            "removed": {},
        }
        # An older screen saves spots without a stacking: the stacking stays.
        await api.put(PATH, json={"boxes": {"s-abc-0": [0, 0, 0.5, 0.5]}}, headers=key(hall))
        kept = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert kept.json()["layout"]["order"] == ["s-abc-0", "c-1f2e"]
        # Put everything back sends an empty stacking.
        await api.put(PATH, json={"boxes": {}, "order": []}, headers=key(hall))
        back = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert back.json()["layout"] == {"boxes": {}, "order": [], "stickers": {}, "removed": {}}


@pytest.mark.asyncio
async def test_stickers_stay_with_their_spot_and_an_older_screen_leaves_them(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from gvas.scheduling.household.screen import STICKERS_MAX, BoardLayout, ScreenError, Sticker

    factory, clock = postgres_session_factory, Clock()
    business_id, _ = await household(factory, clock)
    screen = HouseholdScreen(factory, clock=clock)
    saved = await screen.save_layout(
        business_id,
        BoardLayout(
            boxes={"p-1": (0.1, 0.1, 0.2, 0.2), "k-tree": (0.5, 0.5, 0.09, 0.14)},
            order=[],
            stickers={"k-tree": Sticker(kind="tree", turn=400), "k-lost": Sticker(kind="star")},
        ),
    )
    # Turned at most half a circle; one without a spot isn't kept.
    assert saved.stickers == {"k-tree": Sticker(kind="tree", turn=180.0)}
    await screen.save_layout(business_id, BoardLayout(boxes={"p-1": (0.2, 0.2, 0.2, 0.2)}))
    kept = await screen.layout(business_id)
    assert kept.stickers == {"k-tree": Sticker(kind="tree", turn=180.0)}
    assert kept.boxes["k-tree"] == (0.5, 0.5, 0.09, 0.14)

    added = await screen.add_sticker(business_id, "🎄")
    layout = await screen.layout(business_id)
    assert layout.stickers is not None and layout.stickers[added].kind == "🎄"
    assert added in layout.boxes
    for _ in range(STICKERS_MAX - 2):
        await screen.add_sticker(business_id, "⭐")
    with pytest.raises(ScreenError):
        await screen.add_sticker(business_id, "⭐")


@pytest.mark.asyncio
async def test_a_screen_saving_an_old_snapshot_keeps_a_texted_sticker(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from gvas.scheduling.household.screen import BoardLayout, Sticker

    factory, clock = postgres_session_factory, Clock()
    business_id, _ = await household(factory, clock)
    screen = HouseholdScreen(factory, clock=clock)
    texted = await screen.add_sticker(business_id, "🎄")
    await screen.save_layout(
        business_id,
        BoardLayout(
            boxes={"k-star": (0.1, 0.1, 0.09, 0.14)}, stickers={"k-star": Sticker(kind="star")}
        ),
    )
    kept = await screen.layout(business_id)
    assert kept.stickers is not None and set(kept.stickers) == {"k-star", texted}
    await screen.save_layout(
        business_id,
        BoardLayout(
            boxes={"k-star": (0.1, 0.1, 0.09, 0.14)},
            stickers={"k-star": Sticker(kind="star")},
            gone=[texted],
        ),
    )
    gone = await screen.layout(business_id)
    assert gone.stickers is not None and set(gone.stickers) == {"k-star"}


@pytest.mark.asyncio
async def test_a_busy_hour_of_moves_never_undoes_a_take_down(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Kitchen, Dec 7: moving stickers used up Settings' 120 changes an hour,
    so the take-down's save was refused and the sticker came back."""

    factory, clock = postgres_session_factory, Clock()
    business_id, _ = await household(factory, clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    kitchen = await links.issue(business_id, "Kitchen")
    screen = HouseholdScreen(factory, clock=clock)
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            screen=screen, changes_per_hour=3, monotonic=lambda: 0.0,
        )
    )  # fmt: skip
    headers = {"Authorization": f"Bearer {kitchen.token}"}
    owl = await screen.add_sticker(business_id, "owl")
    boat = await screen.add_sticker(business_id, "boat")
    stickers = {owl: {"kind": "owl", "turn": 0}, boat: {"kind": "boat", "turn": 0}}
    boxes = {owl: [0.1, 0.1, 0.09, 0.14], boat: [0.5, 0.5, 0.09, 0.14]}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        for i in range(10):
            boxes[owl] = [0.1 + i / 100, 0.1, 0.09, 0.14]
            moved = await api.put(
                PATH, json={"boxes": boxes, "stickers": stickers}, headers=headers
            )
            assert moved.status_code == 200
        del boxes[boat], stickers[boat]
        down = await api.put(
            PATH, json={"boxes": boxes, "stickers": stickers, "gone": [boat]}, headers=headers
        )
        assert down.status_code == 200 and set(down.json()["stickers"]) == {owl}
        # Settings still has its own allowance.
        settings = await api.get("/v1/household/display/settings", headers=headers)
        assert settings.status_code == 200
        # Later saves (and a reload) keep it down.
        await api.put(PATH, json={"boxes": boxes, "stickers": stickers}, headers=headers)
        view = await api.get("/v1/household/display", params=WEEK, headers=headers)
        assert set(view.json()["layout"]["stickers"]) == {owl}


@pytest.mark.asyncio
async def test_a_take_down_sent_on_its_own_leaves_the_rest_of_the_board(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """The screen's retry for a take-down that didn't save: only that sticker comes off,
    and newer moves made on another screen stay put."""

    factory, clock = postgres_session_factory, Clock()
    business_id, _ = await household(factory, clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    kitchen = await links.issue(business_id, "Kitchen")
    screen = HouseholdScreen(factory, clock=clock)
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            screen=screen, layout_saves_per_hour=0, monotonic=lambda: 0.0,
        )
    )  # fmt: skip
    headers = {"Authorization": f"Bearer {kitchen.token}"}
    owl = await screen.add_sticker(business_id, "owl")
    boat = await screen.add_sticker(business_id, "boat")
    moved = (0.42, 0.3, 0.09, 0.14)
    await screen.save_layout(
        business_id,
        BoardLayout(
            boxes={owl: moved, boat: (0.5, 0.5, 0.09, 0.14)},
            stickers={owl: Sticker(kind="owl"), boat: Sticker(kind="boat")},
        ),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        # Even with the board's allowance used up, a take-down gets through.
        refused = await api.put(PATH, json={"boxes": {}, "stickers": {}}, headers=headers)
        assert refused.status_code == 429
        down = await api.delete(f"/v1/household/display/board/stickers/{boat}", headers=headers)
        assert down.status_code == 204
        again = await api.delete(f"/v1/household/display/board/stickers/{boat}", headers=headers)
        assert again.status_code == 204
        bad = await api.delete("/v1/household/display/board/stickers/c-card", headers=headers)
        assert bad.status_code == 422
        stranger = await api.delete(f"/v1/household/display/board/stickers/{owl}")
        assert stranger.status_code == 401
    kept = await screen.layout(business_id)
    assert set(kept.stickers or {}) == {owl}
    assert kept.boxes[owl] == moved and boat not in kept.boxes


@pytest.mark.asyncio
async def test_a_take_down_goes_to_recently_removed_for_30_days(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from datetime import timedelta

    factory, clock = postgres_session_factory, Clock()
    business_id, _ = await household(factory, clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    kitchen = await links.issue(business_id, "Kitchen")
    screen = HouseholdScreen(factory, clock=clock)
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            screen=screen,
        )
    )  # fmt: skip
    headers = {"Authorization": f"Bearer {kitchen.token}"}
    owl = await screen.add_sticker(business_id, "owl")
    boat = await screen.add_sticker(business_id, "boat")
    spot = (await screen.layout(business_id)).boxes[boat]
    owl_box = list((await screen.layout(business_id)).boxes[owl])

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        down = await api.put(
            PATH,
            json={"boxes": {owl: owl_box}, "stickers": {owl: {"kind": "owl", "turn": 0}},
                  "gone": [boat]},
            headers=headers,
        )  # fmt: skip
        assert down.status_code == 200
        view = await api.get("/v1/household/display", params=WEEK, headers=headers)
        removed = view.json()["layout"]["removed"]
        assert set(removed) == {boat} and removed[boat]["kind"] == "boat"
        # A screen's own copy of Recently removed changes nothing.
        await api.put(
            PATH,
            json={"boxes": {owl: owl_box}, "stickers": {owl: {"kind": "owl", "turn": 0}}},
            headers=headers,
        )
        back = await api.post(f"/v1/household/display/board/stickers/{boat}/back",
                              headers=headers)  # fmt: skip
        assert back.status_code == 204
        layout = await screen.layout(business_id)
        assert set(layout.stickers or {}) == {owl, boat} and layout.boxes[boat] == spot
        assert layout.removed == {}
        again = await api.post(f"/v1/household/display/board/stickers/{boat}/back",
                               headers=headers)  # fmt: skip
        assert again.status_code == 404

        # The take-down sent on its own keeps it too; emptying ends it.
        await api.delete(f"/v1/household/display/board/stickers/{owl}", headers=headers)
        assert set((await screen.layout(business_id)).removed or {}) == {owl}
        emptied = await api.delete("/v1/household/display/board/removed", headers=headers)
        assert emptied.status_code == 204
        assert (await screen.layout(business_id)).removed == {}

    # An undo of putting one up isn't kept; one removed 30 days ago is gone.
    await screen.remove_sticker(business_id, boat)
    assert (await screen.layout(business_id)).removed == {}
    texted = await screen.add_sticker(business_id, "star")
    await screen.remove_sticker(business_id, texted, keep=True)
    clock.advance(timedelta(days=30))
    assert (await screen.layout(business_id)).removed == {}
    assert not await screen.put_back_sticker(business_id, texted)
