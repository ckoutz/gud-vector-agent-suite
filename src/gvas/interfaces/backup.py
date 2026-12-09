"""The daily backup by hand: make one now, check the newest, or load one into a
throwaway database to prove it restores. Never into the live database.

    gvas-backup now                       # today's copy, if not made yet
    gvas-backup list                      # the days kept
    gvas-backup check                     # newest copy reads back; its pictures are kept
    gvas-backup restore --into postgresql+asyncpg://.../throwaway [--day YYYY-MM-DD]
"""

import argparse
import asyncio
import json
from collections.abc import Sequence
from datetime import date

from sqlalchemy.engine import make_url

from gvas.composition.production import build_production_runtime, household_backups
from gvas.config import normalize_async_database_url
from gvas.infrastructure.backups import BackupError, Backups, Restored
from gvas.infrastructure.db import create_engine


def _same_database(one: str, other: str) -> bool:
    a, b = (
        make_url(normalize_async_database_url(one)),
        make_url(normalize_async_database_url(other)),
    )
    return (a.host, a.port or 5432, a.database) == (b.host, b.port or 5432, b.database)


def _report(restored: Restored) -> dict[str, object]:
    return {
        "day": str(restored.day),
        "tables": len(restored.rows),
        "rows": sum(restored.rows.values()),
        "pictures": restored.pictures,
        "missing_pictures": len(restored.missing),
    }


async def _restore(backups: Backups, into: str, day: date | None) -> Restored:
    engine = create_engine(into)
    try:
        return await backups.restore_into(engine, day)
    finally:
        await engine.dispose()


async def _run(arguments: argparse.Namespace) -> int:
    runtime = build_production_runtime()
    try:
        backups = household_backups(runtime)
        if backups is None:
            raise BackupError("backups need GVAS_R2_* storage and GVAS_BACKUP_ENABLED")
        if arguments.command == "now":
            print(await backups.run_due() or "already made today (or before the backup hour)")
        elif arguments.command == "list":
            print("\n".join(str(d) for d in await backups.days()) or "no copies yet")
        elif arguments.command == "check":
            print(json.dumps(_report(await backups.check())))
        else:
            if _same_database(arguments.into, runtime.settings.app.database_url):
                raise BackupError("refusing: that is the live database")
            day = date.fromisoformat(arguments.day) if arguments.day else None
            print(json.dumps(_report(await _restore(backups, arguments.into, day))))
    finally:
        await runtime.aclose()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The daily backup, by hand")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("now")
    commands.add_parser("list")
    commands.add_parser("check")
    restore = commands.add_parser("restore")
    restore.add_argument("--into", required=True, help="an empty throwaway database's URL")
    restore.add_argument("--day")
    return asyncio.run(_run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
