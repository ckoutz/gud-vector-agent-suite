"""Daily copies of the whole database and every stored picture, kept apart from
the live database (in R2, under ``backups/``) for 30 days.

Nothing here writes to a live table or a live picture: the live side is only
read, and only keys under ``backups/`` are ever written or deleted. A copy is
loaded only into an empty database (a throwaway), never into the live one.
"""

import asyncio
import gzip
import hashlib
import json
import logging
from base64 import b64decode, b64encode
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import Table, func, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine

from gvas.config import ObjectStorageSettings
from gvas.infrastructure.models import Base

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client

logger = logging.getLogger(__name__)

BACKUP_PREFIX = "backups/"
DB_PREFIX = BACKUP_PREFIX + "db/"
MANIFEST_PREFIX = BACKUP_PREFIX + "manifests/"
OBJECT_PREFIX = BACKUP_PREFIX + "objects/"
#: Every live picture and sticker sits under this prefix.
LIVE_PREFIX = "tenant/"
FORMAT = 1
HOME_ZONE = ZoneInfo("America/Los_Angeles")
_CHUNK = 500


class BackupError(Exception):
    pass


def _guard(key: str) -> str:
    if not key.startswith(BACKUP_PREFIX):
        raise BackupError(f"refusing to write outside {BACKUP_PREFIX}: {key}")
    return key


class BackupStore(Protocol):
    async def list(self, prefix: str) -> dict[str, str]:
        """Key -> ETag under ``prefix`` (live keys, or backup keys)."""
        ...

    async def get(self, key: str) -> bytes: ...

    async def put(self, key: str, content: bytes) -> None:
        """Only under ``backups/``."""
        ...

    async def copy_in(self, live_key: str, key: str, etag: str) -> None:
        """Copies a live object to ``key`` under ``backups/``, only while it is
        still version ``etag`` (else BackupError); the live one is untouched."""
        ...

    async def delete(self, keys: Sequence[str]) -> None:
        """Only under ``backups/``."""
        ...


def _etag(content: bytes) -> str:
    return hashlib.md5(content, usedforsecurity=False).hexdigest()


class InMemoryBackupStore:
    def __init__(self, live: dict[str, bytes] | None = None) -> None:
        self.live: dict[str, bytes] = dict(live or {})
        self.kept: dict[str, bytes] = {}

    def _side(self, key: str) -> dict[str, bytes]:
        return self.kept if key.startswith(BACKUP_PREFIX) else self.live

    async def list(self, prefix: str) -> dict[str, str]:
        side = self._side(prefix)
        return {k: _etag(v) for k, v in side.items() if k.startswith(prefix)}

    async def get(self, key: str) -> bytes:
        try:
            return self._side(key)[key]
        except KeyError as error:
            raise BackupError(f"no such object: {key}") from error

    async def put(self, key: str, content: bytes) -> None:
        self.kept[_guard(key)] = content

    async def copy_in(self, live_key: str, key: str, etag: str) -> None:
        content = await self.get(live_key)
        if _etag(content) != etag:
            raise BackupError(f"{live_key} changed while copying")
        self.kept[_guard(key)] = content

    async def delete(self, keys: Sequence[str]) -> None:
        for key in keys:
            self.kept.pop(_guard(key), None)


def _client(settings: ObjectStorageSettings) -> "S3Client":
    return boto3.client(
        "s3",
        endpoint_url=settings.endpoint_url,
        aws_access_key_id=settings.access_key_id,
        aws_secret_access_key=settings.secret_access_key,
        region_name=settings.region,
        config=Config(signature_version="s3v4", retries={"max_attempts": 3, "mode": "standard"}),
    )


class R2BackupStore:
    """Reads the live bucket; writes copies to ``into`` (by default the same
    bucket, under ``backups/``), with its own key when it is a separate bucket."""

    def __init__(self, live: ObjectStorageSettings, into: ObjectStorageSettings) -> None:
        self._live_bucket = live.bucket
        self._into_bucket = into.bucket
        self._live = _client(live)
        self._same = (live.account_id, live.access_key_id) == (into.account_id, into.access_key_id)
        self._into = self._live if self._same else _client(into)

    def _list(self, client: "S3Client", bucket: str, prefix: str) -> dict[str, str]:
        found: dict[str, str] = {}
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                found[item["Key"]] = item["ETag"].strip('"')
        return found

    async def list(self, prefix: str) -> dict[str, str]:
        mine = prefix.startswith(BACKUP_PREFIX)
        client, bucket = (
            (self._into, self._into_bucket) if mine else (self._live, self._live_bucket)
        )
        try:
            return await asyncio.to_thread(self._list, client, bucket, prefix)
        except (BotoCoreError, ClientError) as error:
            raise BackupError(f"couldn't list {prefix}") from error

    async def get(self, key: str) -> bytes:
        mine = key.startswith(BACKUP_PREFIX)
        client, bucket = (
            (self._into, self._into_bucket) if mine else (self._live, self._live_bucket)
        )
        try:
            response = await asyncio.to_thread(client.get_object, Bucket=bucket, Key=key)
            body: bytes = await asyncio.to_thread(response["Body"].read)
        except (BotoCoreError, ClientError) as error:
            raise BackupError(f"couldn't read {key}") from error
        return body

    async def put(self, key: str, content: bytes) -> None:
        try:
            await asyncio.to_thread(
                self._into.put_object, Bucket=self._into_bucket, Key=_guard(key), Body=content
            )
        except (BotoCoreError, ClientError) as error:
            raise BackupError(f"couldn't write {key}") from error

    async def copy_in(self, live_key: str, key: str, etag: str) -> None:
        if not self._same:
            # Pictures are single-part uploads, so their ETag is the MD5 of the bytes.
            content = await self.get(live_key)
            if _etag(content) != etag:
                raise BackupError(f"{live_key} changed while copying")
            await self.put(key, content)
            return
        try:
            await asyncio.to_thread(
                self._into.copy_object,
                Bucket=self._into_bucket,
                Key=_guard(key),
                CopySource={"Bucket": self._live_bucket, "Key": live_key},
                CopySourceIfMatch=etag,
            )
        except (BotoCoreError, ClientError) as error:
            raise BackupError(f"couldn't copy {live_key}") from error

    async def delete(self, keys: Sequence[str]) -> None:
        guarded = [_guard(k) for k in keys]
        for start in range(0, len(guarded), 1000):
            batch: Any = [{"Key": k} for k in guarded[start : start + 1000]]
            try:
                response = await asyncio.to_thread(
                    self._into.delete_objects,
                    Bucket=self._into_bucket,
                    Delete={"Objects": batch, "Quiet": True},
                )
            except (BotoCoreError, ClientError) as error:
                raise BackupError("couldn't prune old copies") from error
            if response.get("Errors"):
                raise BackupError("couldn't prune old copies")


_TAGS: dict[str, Callable[[Any], Any]] = {
    "$uuid": UUID,
    "$dt": datetime.fromisoformat,
    "$d": date.fromisoformat,
    "$t": time.fromisoformat,
    "$td": lambda s: timedelta(seconds=s),
    "$dec": Decimal,
    "$b": b64decode,
}


def _encode(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, UUID):
        return {"$uuid": str(value)}
    if isinstance(value, datetime):
        return {"$dt": value.isoformat()}
    if isinstance(value, date):
        return {"$d": value.isoformat()}
    if isinstance(value, time):
        return {"$t": value.isoformat()}
    if isinstance(value, timedelta):
        return {"$td": value.total_seconds()}
    if isinstance(value, Decimal):
        return {"$dec": str(value)}
    if isinstance(value, bytes | memoryview):
        return {"$b": b64encode(bytes(value)).decode()}
    if isinstance(value, list | tuple):
        return [_encode(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _encode(v) for k, v in value.items()}
    raise BackupError(f"can't copy a {type(value).__name__}")


def _decode(value: Any) -> Any:
    if isinstance(value, list):
        return [_decode(v) for v in value]
    if isinstance(value, dict):
        if len(value) == 1:
            ((tag, raw),) = value.items()
            if tag in _TAGS:
                return _TAGS[tag](raw)
        return {k: _decode(v) for k, v in value.items()}
    return value


async def dump(engine: AsyncEngine, now: datetime) -> bytes:
    """Every table, as one consistent read, gzipped JSON."""

    tables: dict[str, Any] = {}
    async with engine.connect() as connection:
        if engine.dialect.name == "postgresql":
            connection = await connection.execution_options(isolation_level="REPEATABLE READ")
        async with connection.begin():
            for table in Base.metadata.sorted_tables:
                rows = (await connection.execute(select(table))).all()
                tables[table.name] = {
                    "columns": [c.name for c in table.columns],
                    "rows": [[_encode(v) for v in row] for row in rows],
                }
    payload = {"format": FORMAT, "at": now.isoformat(), "tables": tables}
    return gzip.compress(json.dumps(payload, separators=(",", ":")).encode())


async def restore(engine: AsyncEngine, data: bytes) -> dict[str, int]:
    """Loads a copy into ``engine``'s database, which must be empty: its tables are
    made if missing, and any row already there stops it before anything is written."""

    payload = json.loads(gzip.decompress(data))
    if payload.get("format") != FORMAT:
        raise BackupError("unknown backup format")
    counts: dict[str, int] = {}
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        for table in Base.metadata.sorted_tables:
            if (await connection.execute(select(func.count()).select_from(table))).scalar():
                raise BackupError("a copy only goes into an empty database")
        for table in Base.metadata.sorted_tables:
            copied = payload["tables"].get(table.name)
            if not copied:
                continue
            names = [n for n in copied["columns"] if n in table.c]
            at = [copied["columns"].index(n) for n in names]
            rows = _parents_first(
                table,
                [
                    {n: _decode(row[i]) for n, i in zip(names, at, strict=True)}
                    for row in copied["rows"]
                ],
            )
            for start in range(0, len(rows), _CHUNK):
                await connection.execute(insert(table), rows[start : start + _CHUNK])
            counts[table.name] = len(rows)
    return counts


def _parents_first(table: Table, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Orders a table's rows so one pointing at another row of it (a card's back
    at its front) comes after that row."""

    links = [
        (fk.parent.name, fk.column.name) for fk in table.foreign_keys if fk.column.table is table
    ]
    if not links:
        return rows
    placed: set[tuple[str, Any]] = set()
    ordered: list[dict[str, Any]] = []
    waiting = rows
    while waiting:
        ready = [
            r
            for r in waiting
            if all(r.get(child) is None or (parent, r[child]) in placed for child, parent in links)
        ]
        if not ready:
            raise BackupError(f"{table.name}: rows point at rows the copy doesn't have")
        ordered.extend(ready)
        placed.update((parent, r[parent]) for r in ready for _, parent in links)
        taken = {id(r) for r in ready}
        waiting = [r for r in waiting if id(r) not in taken]
    return ordered


@dataclass(frozen=True)
class Restored:
    day: date
    rows: dict[str, int]
    pictures: int
    missing: tuple[str, ...]


class Backups:
    def __init__(
        self,
        engine: AsyncEngine,
        store: BackupStore,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        zone: ZoneInfo = HOME_ZONE,
        hour: int = 3,
        keep_days: int = 30,
    ) -> None:
        self._engine = engine
        self._store = store
        self._clock = clock
        self._zone = zone
        self._hour = hour
        self._keep = keep_days
        self._done: date | None = None

    async def run_due(self) -> date | None:
        """Once a day, from ``hour`` local time; a day already copied is skipped."""

        local = self._clock().astimezone(self._zone)
        day = local.date()
        if local.hour < self._hour or self._done == day:
            return None
        # The manifest goes last, so a day whose copy broke off is made again.
        if f"{MANIFEST_PREFIX}{day}.json" in await self._store.list(MANIFEST_PREFIX):
            self._done = day
            return None
        await self.back_up(day)
        return day

    async def back_up(self, day: date) -> None:
        await self._store.put(f"{DB_PREFIX}{day}.json.gz", await dump(self._engine, self._clock()))
        live = await self._store.list(LIVE_PREFIX)
        kept = await self._store.list(OBJECT_PREFIX)
        manifest: dict[str, str] = {}
        for key, etag in sorted(live.items()):
            # One copy per version of each picture, so a day's manifest stays exact.
            copy = f"{OBJECT_PREFIX}{key}@{etag}"
            if copy not in kept:
                await self._store.copy_in(key, copy, etag)
            manifest[key] = copy
        await self._store.put(
            f"{MANIFEST_PREFIX}{day}.json", json.dumps(manifest, separators=(",", ":")).encode()
        )
        self._done = day
        await self.prune(day)
        logger.info("backup %s: database and %d pictures copied", day, len(manifest))

    async def prune(self, day: date) -> None:
        """Copies older than ``keep_days``, and pictures no kept day still lists."""

        oldest = day - timedelta(days=self._keep - 1)
        old = []
        for prefix in (DB_PREFIX, MANIFEST_PREFIX):
            for key in await self._store.list(prefix):
                kept_day = _day_of(key)
                if kept_day is not None and kept_day < oldest:
                    old.append(key)
        if old:
            await self._store.delete(old)
        kept: set[str] = set()
        for key in await self._store.list(MANIFEST_PREFIX):
            kept.update(json.loads(await self._store.get(key)).values())
        unused = [k for k in await self._store.list(OBJECT_PREFIX) if k not in kept]
        if unused:
            await self._store.delete(unused)

    async def days(self) -> list[date]:
        """Days whose copy finished: the dump and its manifest are both there."""

        dumps = {_day_of(k) for k in await self._store.list(DB_PREFIX)}
        found = {_day_of(k) for k in await self._store.list(MANIFEST_PREFIX)} & dumps
        return sorted(d for d in found if d is not None)

    async def _pictures(self, day: date) -> tuple[int, tuple[str, ...]]:
        manifest = json.loads(await self._store.get(f"{MANIFEST_PREFIX}{day}.json"))
        kept = await self._store.list(OBJECT_PREFIX)
        return len(manifest), tuple(k for k, copy in manifest.items() if copy not in kept)

    async def _day(self, day: date | None) -> date:
        days = await self.days()
        if not days:
            raise BackupError("no copies yet")
        day = day or days[-1]
        if day not in days:
            raise BackupError(f"no copy for {day}")
        return day

    async def check(self, day: date | None = None) -> Restored:
        """Reads a day's copy (the newest by default) back without loading it
        anywhere: rows per table, and whether every picture it listed is kept."""

        day = await self._day(day)
        rows = _read(await self._store.get(f"{DB_PREFIX}{day}.json.gz"))
        pictures, missing = await self._pictures(day)
        return Restored(day, rows, pictures, missing)

    async def restore_into(self, engine: AsyncEngine, day: date | None = None) -> Restored:
        """Loads a day's copy (the newest by default) into an empty throwaway
        database, and checks that every picture that day listed is kept."""

        day = await self._day(day)
        rows = await restore(engine, await self._store.get(f"{DB_PREFIX}{day}.json.gz"))
        pictures, missing = await self._pictures(day)
        return Restored(day, rows, pictures, missing)


def _read(data: bytes) -> dict[str, int]:
    payload = json.loads(gzip.decompress(data))
    if payload.get("format") != FORMAT:
        raise BackupError("unknown backup format")
    counts = {}
    for name, copied in payload["tables"].items():
        for row in copied["rows"]:
            _decode(row)
        counts[name] = len(copied["rows"])
    return counts


def _day_of(key: str) -> date | None:
    name = key.rsplit("/", 1)[-1].split(".", 1)[0]
    try:
        return date.fromisoformat(name)
    except ValueError:
        return None
