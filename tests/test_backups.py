"""The daily backup: a whole copy that loads back into an empty throwaway
database, picture copies kept by version, 30 days kept, and the live side
(tables and pictures) never written."""

import os
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from gvas.infrastructure.backups import (
    DB_PREFIX,
    MANIFEST_PREFIX,
    OBJECT_PREFIX,
    BackupError,
    Backups,
    InMemoryBackupStore,
    dump,
    restore,
)
from gvas.infrastructure.models import Base
from gvas.interfaces.backup import _same_database
from gvas.scheduling.household.records import HouseholdStickerRecord
from gvas.scheduling.household.screen import HouseholdScreen
from scheduling_fixtures import Clock
from test_household_reminders import LA, _household

NOW = datetime(2026, 12, 9, 11, 30, tzinfo=UTC)  # 3:30 AM in Concord


def _engine(factory: async_sessionmaker[AsyncSession]) -> AsyncEngine:
    bind = factory.kw["bind"]
    assert isinstance(bind, AsyncEngine)
    return bind


async def _seed(factory: async_sessionmaker[AsyncSession]) -> None:
    business_id, _ = await _household(factory, Clock(NOW))
    async with factory() as session, session.begin():
        session.add(
            HouseholdStickerRecord(
                id=uuid4(),
                business_id=business_id,
                digest="d" * 64,
                title="Paper rose",
                width=600,
                height=400,
                created_at=NOW,
            )
        )
    await HouseholdScreen(factory, clock=lambda: NOW).add_sticker(business_id, "tree")


async def _everything(engine: AsyncEngine) -> dict[str, list[tuple[object, ...]]]:
    async with engine.connect() as connection:
        return {
            t.name: sorted(
                (tuple(r) for r in (await connection.execute(select(t))).all()), key=repr
            )
            for t in Base.metadata.sorted_tables
        }


async def _empty_sqlite() -> AsyncEngine:
    return create_async_engine("sqlite+aiosqlite:///:memory:")


@pytest.mark.asyncio
async def test_a_copy_loads_back_into_an_empty_database_exactly(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    live = _engine(session_factory)
    before = await _everything(live)
    data = await dump(live, NOW)
    throwaway = await _empty_sqlite()
    try:
        counts = await restore(throwaway, data)
        assert counts["household_my_stickers"] == 1
        assert await _everything(throwaway) == before
        # Into a database that already has rows: refused before anything is written.
        with pytest.raises(BackupError):
            await restore(throwaway, data)
        with pytest.raises(BackupError):
            await restore(live, data)
    finally:
        await throwaway.dispose()
    assert await _everything(live) == before


@pytest.mark.asyncio
async def test_a_postgres_copy_restores_into_a_throwaway_database(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(postgres_session_factory)
    live = _engine(postgres_session_factory)
    before = await _everything(live)
    data = await dump(live, NOW)
    name = f"gvas_restore_{uuid4().hex[:12]}"
    admin = create_async_engine(os.environ["GVAS_TEST_DATABASE_URL"], isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.execute(text(f'CREATE DATABASE "{name}"'))
    throwaway = create_async_engine(live.url.set(database=name))
    try:
        await restore(throwaway, data)
        assert await _everything(throwaway) == before
    finally:
        await throwaway.dispose()
        async with admin.connect() as connection:
            await connection.execute(text(f'DROP DATABASE "{name}"'))
        await admin.dispose()
    assert await _everything(live) == before


@pytest.mark.asyncio
async def test_daily_copy_keeps_30_days_and_never_touches_live_pictures(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    live_pictures = {
        "tenant/a/household-pictures/1/original": b"one",
        "tenant/a/household-pictures/2/original": b"two",
    }
    store = InMemoryBackupStore(live_pictures)
    clock = Clock(NOW - timedelta(hours=1))  # 2:30 AM: before the backup hour
    backups = Backups(_engine(session_factory), store, clock=clock, zone=LA, keep_days=30)
    assert await backups.run_due() is None
    clock.now = NOW
    assert await backups.run_due() == date(2026, 12, 9)
    assert await backups.run_due() is None  # once a day
    assert set(store.kept) == {
        f"{DB_PREFIX}2026-12-09.json.gz",
        f"{MANIFEST_PREFIX}2026-12-09.json",
        *(f"{OBJECT_PREFIX}{k}@{v}" for k, v in (await store.list("tenant/")).items()),
    }
    checked = await backups.check()
    assert checked.pictures == 2 and checked.missing == ()
    assert checked.rows["household_my_stickers"] == 1

    # A picture changed and one deleted live: the old versions stay while a kept day lists them.
    one = "tenant/a/household-pictures/1/original"
    first_one = f"{OBJECT_PREFIX}{one}@{(await store.list('tenant/'))[one]}"
    store.live["tenant/a/household-pictures/1/original"] = b"one, re-cropped"
    del store.live["tenant/a/household-pictures/2/original"]
    clock.now = NOW + timedelta(days=1)
    assert await backups.run_due() == date(2026, 12, 10)
    assert first_one in store.kept
    assert len([k for k in store.kept if k.startswith(OBJECT_PREFIX)]) == 3

    # 30 days on, the first day's copy and the pictures only it listed go.
    clock.now = NOW + timedelta(days=30)
    await backups.run_due()
    assert await backups.days() == [date(2026, 12, 10), date(2027, 1, 8)]
    assert first_one not in store.kept
    assert store.live == {"tenant/a/household-pictures/1/original": b"one, re-cropped"}

    throwaway = await _empty_sqlite()
    try:
        restored = await backups.restore_into(throwaway, date(2026, 12, 10))
    finally:
        await throwaway.dispose()
    assert restored.rows["household_my_stickers"] == 1 and restored.missing == ()


@pytest.mark.asyncio
async def test_only_backup_keys_are_ever_written_or_deleted() -> None:
    store = InMemoryBackupStore({"tenant/a/x": b"live"})
    for attempt in (
        store.put("tenant/a/x", b"over"),
        store.delete(["tenant/a/x"]),
        store.copy_in("tenant/a/x", "tenant/a/y"),
    ):
        with pytest.raises(BackupError):
            await attempt
    assert store.live == {"tenant/a/x": b"live"}


def test_restore_refuses_the_live_database() -> None:
    live = "postgresql://u:p@db.internal:5432/railway"
    assert _same_database("postgresql+asyncpg://other:pw@db.internal/railway", live)
    assert not _same_database("postgresql+asyncpg://u:p@localhost:5432/throwaway", live)
