"""Managed object custody adapters (design §5, D7b).

Only this module knows buckets, keys, endpoints, credentials and presigned
URLs. Domain and application code receives opaque ``AttachmentReference``
locators, which are reversible here and nowhere else.
"""

import asyncio
import hashlib
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid5

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from gvas.config import ObjectStorageSettings
from gvas.domain.identifiers import BusinessId
from gvas.domain.messages import AttachmentPayload, AttachmentReference
from gvas.domain.object_storage import (
    ObjectCustodyError,
    ObjectCustodyRequest,
    ObjectCustodyTarget,
    StoredObject,
    content_digest,
)
from gvas.scheduling.household.pictures import PictureError

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client

OBJECT_LOCATOR_NAMESPACE = UUID("6b9c2f74-1d38-5a41-9e07-5f8c3b2a4d16")
TENANT_KEY_PREFIX = "tenant"


def tenant_key_prefix(business_id: BusinessId) -> str:
    return f"{TENANT_KEY_PREFIX}/{business_id}/"


def tenant_object_key(target: ObjectCustodyTarget) -> str:
    """Every object lives under its tenant's prefix (accepted owner decision)."""

    return f"{tenant_key_prefix(target.business_id)}{target.scope}/{target.name}"


def encode_locator(scheme: str, key: str) -> str:
    token = urlsafe_b64encode(key.encode()).decode().rstrip("=")
    return f"{scheme}:{token}"


def decode_locator(scheme: str, locator: str) -> str:
    prefix = f"{scheme}:"
    if not locator.startswith(prefix):
        raise ObjectCustodyError("attachment locator was not issued by this object store")
    token = locator[len(prefix) :]
    padding = "=" * (-len(token) % 4)
    try:
        return urlsafe_b64decode(token + padding).decode()
    except (ValueError, UnicodeDecodeError) as error:
        raise ObjectCustodyError("attachment locator is malformed") from error


def tenant_key_of(scheme: str, business_id: BusinessId, artifact: AttachmentReference) -> str:
    """Reverse a locator, refusing any key outside the caller's tenant prefix.

    Locators are opaque but not secret, so tenant isolation cannot rest on the
    caller merely not knowing another business's reference.
    """

    key = decode_locator(scheme, artifact.locator)
    if not key.startswith(tenant_key_prefix(business_id)):
        raise ObjectCustodyError("object belongs to another business")
    return key


def _artifact(
    scheme: str, key: str, request: ObjectCustodyRequest, byte_size: int
) -> AttachmentReference:
    return AttachmentReference(
        attachment_id=uuid5(OBJECT_LOCATOR_NAMESPACE, key),
        media_kind=request.media_kind,
        locator=encode_locator(scheme, key),
        mime_type=request.media_type,
        filename=request.filename,
        byte_size=byte_size,
    )


class InMemoryObjectStorage:
    """Deterministic stand-in for R2 used by tests and local runs."""

    SCHEME = "mem"

    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._objects))

    async def put(self, request: ObjectCustodyRequest) -> StoredObject:
        key = tenant_object_key(request)
        existing = self._objects.get(key)
        if existing is not None and existing != request.content:
            raise ObjectCustodyError("object key already holds different content")
        self._objects[key] = request.content
        return StoredObject(
            artifact=_artifact(self.SCHEME, key, request, len(request.content)),
            content_digest=content_digest(request.content),
            byte_size=len(request.content),
            media_type=request.media_type,
        )

    async def fetch(
        self, business_id: BusinessId, artifact: AttachmentReference
    ) -> AttachmentPayload:
        key = tenant_key_of(self.SCHEME, business_id, artifact)
        content = self._objects.get(key)
        if content is None:
            raise ObjectCustodyError("object is not in custody")
        return AttachmentPayload(
            content=content, mime_type=artifact.mime_type, filename=artifact.filename
        )

    def presigned_get_url(
        self, business_id: BusinessId, artifact: AttachmentReference, *, expires_in: int = 900
    ) -> str:
        key = tenant_key_of(self.SCHEME, business_id, artifact)
        return f"https://in-memory.invalid/{key}?expires_in={expires_in}"

    def presigned_put_url(self, target: ObjectCustodyTarget, *, expires_in: int = 900) -> str:
        return f"https://in-memory.invalid/{tenant_object_key(target)}?expires_in={expires_in}"


class R2ObjectStorage:
    """Cloudflare R2 over its S3-compatible API.

    boto3 is used rather than hand-rolled SigV4 because R2's S3 surface is the
    contract we depend on, including presigned URLs; blocking calls are pushed
    to a worker thread so the async call sites stay non-blocking.
    """

    SCHEME = "r2"

    def __init__(self, settings: ObjectStorageSettings) -> None:
        if not settings.is_configured:
            raise ObjectCustodyError("object storage is not configured")
        self._settings = settings
        self._client: S3Client = boto3.client(
            "s3",
            endpoint_url=settings.endpoint_url,
            aws_access_key_id=settings.access_key_id,
            aws_secret_access_key=settings.secret_access_key,
            region_name=settings.region,
            config=Config(
                signature_version="s3v4",
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )

    async def put(self, request: ObjectCustodyRequest) -> StoredObject:
        key = tenant_object_key(request)
        digest = content_digest(request.content)
        try:
            await asyncio.to_thread(self._put_object, key, request)
        except (BotoCoreError, ClientError) as error:
            raise ObjectCustodyError("object store rejected the upload") from error
        return StoredObject(
            artifact=_artifact(self.SCHEME, key, request, len(request.content)),
            content_digest=digest,
            byte_size=len(request.content),
            media_type=request.media_type,
        )

    def _put_object(self, key: str, request: ObjectCustodyRequest) -> None:
        if request.media_type is None:
            self._client.put_object(Bucket=self._settings.bucket, Key=key, Body=request.content)
            return
        self._client.put_object(
            Bucket=self._settings.bucket,
            Key=key,
            Body=request.content,
            ContentType=request.media_type,
        )

    async def fetch(
        self, business_id: BusinessId, artifact: AttachmentReference
    ) -> AttachmentPayload:
        key = tenant_key_of(self.SCHEME, business_id, artifact)
        try:
            content = await asyncio.to_thread(self._get_object, key)
        except (BotoCoreError, ClientError) as error:
            raise ObjectCustodyError("object is not retrievable from custody") from error
        return AttachmentPayload(
            content=content, mime_type=artifact.mime_type, filename=artifact.filename
        )

    def _get_object(self, key: str) -> bytes:
        response = self._client.get_object(Bucket=self._settings.bucket, Key=key)
        body: bytes = response["Body"].read()
        return body

    def presigned_get_url(
        self, business_id: BusinessId, artifact: AttachmentReference, *, expires_in: int = 900
    ) -> str:
        return self._presign(
            "get_object", tenant_key_of(self.SCHEME, business_id, artifact), expires_in
        )

    def presigned_put_url(self, target: ObjectCustodyTarget, *, expires_in: int = 900) -> str:
        return self._presign("put_object", tenant_object_key(target), expires_in)

    def _presign(self, operation: str, key: str, expires_in: int) -> str:
        url: str = self._client.generate_presigned_url(
            operation,
            Params={"Bucket": self._settings.bucket, "Key": key},
            ExpiresIn=expires_in,
        )
        return url


def picture_key(business_id: UUID, picture_id: UUID, name: str) -> str:
    return f"{tenant_key_prefix(BusinessId(business_id))}household-pictures/{picture_id}/{name}"


class R2PictureStore:
    def __init__(self, settings: ObjectStorageSettings) -> None:
        self._bucket = settings.bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=settings.endpoint_url,
            aws_access_key_id=settings.access_key_id,
            aws_secret_access_key=settings.secret_access_key,
            region_name=settings.region,
            config=Config(
                signature_version="s3v4", retries={"max_attempts": 3, "mode": "standard"}
            ),
        )

    async def put(
        self, business_id: UUID, picture_id: UUID, name: str, content: bytes, media_type: str
    ) -> None:
        key = picture_key(business_id, picture_id, name)
        try:
            await asyncio.to_thread(
                self._client.put_object,
                Bucket=self._bucket,
                Key=key,
                Body=content,
                ContentType=media_type,
            )
        except (BotoCoreError, ClientError) as error:
            raise PictureError("Couldn't save the picture.") from error

    async def get(self, business_id: UUID, picture_id: UUID, name: str) -> bytes:
        key = picture_key(business_id, picture_id, name)
        try:
            response = await asyncio.to_thread(
                self._client.get_object, Bucket=self._bucket, Key=key
            )
            body: bytes = await asyncio.to_thread(response["Body"].read)
        except (BotoCoreError, ClientError) as error:
            raise PictureError("No such picture.") from error
        return body

    async def delete(self, business_id: UUID, picture_id: UUID, names: Sequence[str]) -> None:
        objects: Any = [{"Key": picture_key(business_id, picture_id, n)} for n in names]
        try:
            response = await asyncio.to_thread(
                self._client.delete_objects,
                Bucket=self._bucket,
                Delete={"Objects": objects, "Quiet": True},
            )
        except (BotoCoreError, ClientError) as error:
            raise PictureError("Couldn't delete the picture.") from error
        if response.get("Errors"):
            raise PictureError("Couldn't delete the picture.")


#: Daily copies (``gvas.infrastructure.backups``) are written only under this prefix.
BACKUP_PREFIX = "backups/"


class BackupError(Exception):
    pass


def backup_guard(key: str) -> str:
    if not key.startswith(BACKUP_PREFIX):
        raise BackupError(f"refusing to write outside {BACKUP_PREFIX}: {key}")
    return key


def backup_etag(content: bytes) -> str:
    return hashlib.md5(content, usedforsecurity=False).hexdigest()


def _backup_client(settings: ObjectStorageSettings) -> "S3Client":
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
        self._live = _backup_client(live)
        self._same = (live.account_id, live.access_key_id) == (into.account_id, into.access_key_id)
        self._into = self._live if self._same else _backup_client(into)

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
                self._into.put_object, Bucket=self._into_bucket, Key=backup_guard(key), Body=content
            )
        except (BotoCoreError, ClientError) as error:
            raise BackupError(f"couldn't write {key}") from error

    async def copy_in(self, live_key: str, key: str, etag: str) -> None:
        if not self._same:
            # Pictures are single-part uploads, so their ETag is the MD5 of the bytes.
            content = await self.get(live_key)
            if backup_etag(content) != etag:
                raise BackupError(f"{live_key} changed while copying")
            await self.put(key, content)
            return
        try:
            await asyncio.to_thread(
                self._into.copy_object,
                Bucket=self._into_bucket,
                Key=backup_guard(key),
                CopySource={"Bucket": self._live_bucket, "Key": live_key},
                CopySourceIfMatch=etag,
            )
        except (BotoCoreError, ClientError) as error:
            raise BackupError(f"couldn't copy {live_key}") from error

    async def delete(self, keys: Sequence[str]) -> None:
        guarded = [backup_guard(k) for k in keys]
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
