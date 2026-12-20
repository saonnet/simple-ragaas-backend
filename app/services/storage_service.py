"""AWS S3 streaming upload helpers."""

import asyncio
from functools import lru_cache
from typing import BinaryIO

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    NoRegionError,
    PartialCredentialsError,
)

from app.core.config import settings
from app.core.exceptions import StorageConfigurationError, StorageUploadError

CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".md": "text/markdown",
    ".txt": "text/plain",
}


def content_type_for_extension(extension: str) -> str:
    """Return the MIME type for a validated ingest extension."""
    return CONTENT_TYPES.get(extension, "application/octet-stream")


def build_object_key(
    *,
    user_id: int,
    index: str,
    sha256: str,
    extension: str,
) -> str:
    """Build a safe, deterministic object key for a raw uploaded document.

    The client-supplied filename is never used in the path. Re-uploading the
    same content to the same index by the same user resolves to the same key.
    """
    return f"user_content/{user_id}/{index}/{sha256}{extension}"


def _require_bucket_name() -> str:
    bucket_name = settings.aws_s3_bucket_name.strip()
    if not bucket_name:
        raise StorageConfigurationError(
            "S3 storage is not configured: set AWS_S3_BUCKET_NAME in .env."
        )
    if bucket_name.startswith("s3://") or "/" in bucket_name:
        raise StorageConfigurationError(
            "AWS_S3_BUCKET_NAME must be the bucket name only, without s3:// "
            "or slashes."
        )
    return bucket_name


@lru_cache(maxsize=1)
def _get_client():
    """Create and cache an S3 client from settings or the AWS credential chain."""
    kwargs: dict[str, str] = {}
    try:
        region = (settings.aws_region or "").strip()
        if region:
            kwargs["region_name"] = region

        endpoint_url = (settings.aws_endpoint_url or "").strip()
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url

        access_key_id = (settings.aws_access_key_id or "").strip()
        secret_access_key = (
            settings.aws_secret_access_key.get_secret_value().strip()
            if settings.aws_secret_access_key
            else ""
        )
        session_token = (
            settings.aws_session_token.get_secret_value().strip()
            if settings.aws_session_token
            else ""
        )

        if access_key_id or secret_access_key:
            if not (access_key_id and secret_access_key):
                raise StorageConfigurationError(
                    "Both AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY must be "
                    "set together."
                )
            kwargs["aws_access_key_id"] = access_key_id
            kwargs["aws_secret_access_key"] = secret_access_key
            if session_token:
                kwargs["aws_session_token"] = session_token

        return boto3.client("s3", **kwargs)
    except StorageConfigurationError:
        raise
    except Exception as exc:
        raise StorageConfigurationError(
            "Failed to initialize the AWS S3 client; check your AWS "
            "credentials and settings."
        ) from exc


def _upload_stream_sync(
    bucket_name: str,
    object_name: str,
    stream: BinaryIO,
    content_type: str,
) -> None:
    """Upload a binary stream to S3 using boto3's streaming transfer manager."""
    client = _get_client()
    transfer_config = TransferConfig(
        multipart_threshold=settings.s3_multipart_threshold,
        multipart_chunksize=settings.s3_multipart_chunksize,
        max_concurrency=settings.s3_max_concurrency,
    )
    client.upload_fileobj(
        stream,
        bucket_name,
        object_name,
        ExtraArgs={"ContentType": content_type},
        Config=transfer_config,
    )


async def upload_stream(
    *,
    user_id: int,
    index: str,
    sha256: str,
    extension: str,
    stream: BinaryIO,
    content_type: str,
) -> str:
    """Stream an open binary file-like object to S3 and return its URI.

    boto3 is synchronous, so the upload runs in a worker thread while reading
    the stream in multipart chunks and the event loop stays unblocked.
    """
    bucket_name = _require_bucket_name()
    object_name = build_object_key(
        user_id=user_id,
        index=index,
        sha256=sha256,
        extension=extension,
    )

    try:
        await asyncio.to_thread(
            _upload_stream_sync,
            bucket_name,
            object_name,
            stream,
            content_type,
        )
    except StorageConfigurationError:
        raise
    except (
        NoCredentialsError,
        PartialCredentialsError,
        NoRegionError,
    ) as exc:
        raise StorageConfigurationError(
            "AWS credentials or region are not configured for S3 uploads."
        ) from exc
    except (BotoCoreError, ClientError, OSError):
        raise StorageUploadError(
            "Failed to upload file to AWS S3."
        )
    except Exception as exc:
        raise StorageUploadError(
            "Failed to upload file to AWS S3."
        ) from exc

    return f"s3://{bucket_name}/{object_name}"
