"""Object storage client (MinIO locally, S3 in production) — the only module
that imports boto3.

Two boto3 clients are held on purpose: presigned URLs embed the endpoint
hostname in the signature, so URLs handed to a browser must be signed against
the *public* endpoint while HEAD/CRUD from inside the network uses the
internal one (see ADR-0003, local-dev consequence).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

from media_platform.core.config import Settings, get_settings


@dataclass(frozen=True)
class ObjectStat:
    size_bytes: int
    content_type: str | None


@dataclass(frozen=True)
class PresignedUpload:
    url: str
    expires_at: datetime


def _client(endpoint: str, settings: Settings) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.object_storage_access_key,
        aws_secret_access_key=settings.object_storage_secret_key,
        # Path-style addressing: MinIO has no wildcard-DNS bucket hosts.
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        region_name="us-east-1",
    )


class ObjectStorage:
    def __init__(self, settings: Settings) -> None:
        self._bucket = settings.object_storage_bucket
        self._upload_ttl = settings.upload_url_ttl_seconds
        self._download_ttl = settings.download_url_ttl_seconds
        self._internal = _client(settings.object_storage_endpoint, settings)
        self._presign = (
            self._internal
            if settings.object_storage_public_endpoint == settings.object_storage_endpoint
            else _client(settings.object_storage_public_endpoint, settings)
        )

    def presign_upload(self, *, key: str, content_type: str) -> PresignedUpload:
        url = self._presign.generate_presigned_url(
            "put_object",
            Params={"Bucket": self._bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=self._upload_ttl,
        )
        return PresignedUpload(
            url=url, expires_at=datetime.now(UTC) + timedelta(seconds=self._upload_ttl)
        )

    def presign_download(self, *, key: str) -> PresignedUpload:
        url = self._presign.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": key},
            ExpiresIn=self._download_ttl,
        )
        return PresignedUpload(
            url=url, expires_at=datetime.now(UTC) + timedelta(seconds=self._download_ttl)
        )

    def download_file(self, *, key: str, dest: str) -> None:
        self._internal.download_file(self._bucket, key, dest)

    def upload_file(self, *, src: str, key: str, content_type: str) -> None:
        self._internal.upload_file(src, self._bucket, key, ExtraArgs={"ContentType": content_type})

    def delete(self, key: str) -> None:
        """Remove an object. Idempotent: S3 and MinIO both treat deleting an
        absent key as success, so a retried reclamation is not an error."""
        self._internal.delete_object(Bucket=self._bucket, Key=key)

    def head(self, key: str) -> ObjectStat | None:
        try:
            resp = self._internal.head_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise
        return ObjectStat(size_bytes=resp["ContentLength"], content_type=resp.get("ContentType"))

    def ensure_bucket(self) -> None:
        """Dev-only convenience (MinIO). Production buckets come from IaC."""
        try:
            self._internal.head_bucket(Bucket=self._bucket)
        except ClientError:
            self._internal.create_bucket(Bucket=self._bucket)

    def ping(self) -> bool:
        try:
            self._internal.head_bucket(Bucket=self._bucket)
            return True
        except Exception:
            return False


@lru_cache
def get_object_storage() -> ObjectStorage:
    """Process-wide client (API request handlers and worker tasks alike)."""
    return ObjectStorage(get_settings())
