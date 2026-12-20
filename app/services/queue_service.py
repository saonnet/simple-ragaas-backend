"""AWS SQS helpers for enqueuing ingestion jobs."""

import asyncio
import json
import uuid
from functools import lru_cache

import boto3
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    NoRegionError,
    PartialCredentialsError,
)

from app.core.config import settings
from app.core.exceptions import (
    QueueConfigurationError,
    QueueDeleteError,
    QueuePublishError,
    QueueReceiveError,
)


def _require_queue_url() -> str:
    queue_url = settings.aws_sqs_queue_url.strip()
    if not queue_url:
        raise QueueConfigurationError(
            "SQS is not configured: set AWS_SQS_QUEUE_URL in .env."
        )
    return queue_url


@lru_cache(maxsize=1)
def _get_client():
    """Create and cache an SQS client from settings or the AWS credential chain."""
    kwargs: dict[str, str] = {}
    try:
        region = (settings.aws_region or "").strip()
        if region:
            kwargs["region_name"] = region

        endpoint_url = (
            settings.aws_sqs_endpoint_url or settings.aws_endpoint_url or ""
        ).strip()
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
                raise QueueConfigurationError(
                    "Both AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY must be "
                    "set together."
                )
            kwargs["aws_access_key_id"] = access_key_id
            kwargs["aws_secret_access_key"] = secret_access_key
            if session_token:
                kwargs["aws_session_token"] = session_token

        return boto3.client("sqs", **kwargs)
    except QueueConfigurationError:
        raise
    except Exception as exc:
        raise QueueConfigurationError(
            "Failed to initialize the AWS SQS client; check your AWS "
            "credentials and settings."
        ) from exc


def _send_message_sync(queue_url: str, document_id: uuid.UUID) -> dict:
    """Send one ingestion job message containing the document ID."""
    client = _get_client()
    body = json.dumps({"document_id": str(document_id)})
    return client.send_message(QueueUrl=queue_url, MessageBody=body)


async def enqueue_document(document_id: uuid.UUID) -> str | None:
    """Publish an ingestion job for a persisted document and return its ID.

    boto3 is synchronous, so the SQS call runs in a worker thread.
    """
    queue_url = _require_queue_url()

    try:
        response = await asyncio.to_thread(
            _send_message_sync,
            queue_url,
            document_id,
        )
    except QueueConfigurationError:
        raise
    except (
        NoCredentialsError,
        PartialCredentialsError,
        NoRegionError,
    ) as exc:
        raise QueueConfigurationError(
            "AWS credentials or region are not configured for SQS."
        ) from exc
    except (BotoCoreError, ClientError, OSError):
        raise QueuePublishError(
            "Failed to enqueue ingestion job in AWS SQS."
        )
    except Exception as exc:
        raise QueuePublishError(
            "Failed to enqueue ingestion job in AWS SQS."
        ) from exc

    return response.get("MessageId")


def _receive_messages_sync(
    queue_url: str,
    max_messages: int,
    wait_time_seconds: int,
    visibility_timeout_seconds: int,
) -> list[dict]:
    """Long-poll SQS and return up to ``max_messages`` messages."""
    client = _get_client()
    response = client.receive_message(
        QueueUrl=queue_url,
        MaxNumberOfMessages=max_messages,
        WaitTimeSeconds=wait_time_seconds,
        VisibilityTimeout=visibility_timeout_seconds,
    )
    return response.get("Messages", [])


async def receive_messages() -> list[dict]:
    """Receive ingestion job messages using the configured SQS settings.

    boto3 is synchronous, so the long-poll call runs in a worker thread.
    """
    queue_url = _require_queue_url()

    try:
        return await asyncio.to_thread(
            _receive_messages_sync,
            queue_url,
            settings.aws_sqs_max_messages,
            settings.aws_sqs_wait_time_seconds,
            settings.aws_sqs_visibility_timeout_seconds,
        )
    except QueueConfigurationError:
        raise
    except (
        NoCredentialsError,
        PartialCredentialsError,
        NoRegionError,
    ) as exc:
        raise QueueConfigurationError(
            "AWS credentials or region are not configured for SQS."
        ) from exc
    except (BotoCoreError, ClientError, OSError) as exc:
        raise QueueReceiveError(
            "Failed to receive ingestion jobs from AWS SQS."
        ) from exc
    except Exception as exc:
        raise QueueReceiveError(
            "Failed to receive ingestion jobs from AWS SQS."
        ) from exc


def _delete_message_sync(queue_url: str, receipt_handle: str) -> None:
    """Delete one acknowledged SQS message."""
    client = _get_client()
    client.delete_message(QueueUrl=queue_url, ReceiptHandle=receipt_handle)


async def delete_message(receipt_handle: str) -> None:
    """Acknowledge an SQS message by deleting it from the queue."""
    queue_url = _require_queue_url()

    try:
        await asyncio.to_thread(
            _delete_message_sync,
            queue_url,
            receipt_handle,
        )
    except QueueConfigurationError:
        raise
    except (
        NoCredentialsError,
        PartialCredentialsError,
        NoRegionError,
    ) as exc:
        raise QueueConfigurationError(
            "AWS credentials or region are not configured for SQS."
        ) from exc
    except (BotoCoreError, ClientError, OSError) as exc:
        raise QueueDeleteError(
            "Failed to delete an acknowledged message from AWS SQS."
        ) from exc
    except Exception as exc:
        raise QueueDeleteError(
            "Failed to delete an acknowledged message from AWS SQS."
        ) from exc
