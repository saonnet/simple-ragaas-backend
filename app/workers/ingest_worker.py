"""SQS worker for the ingestion pipeline.

The worker consumes ingestion messages, marks the document processing,
downloads the stored object from S3, extracts normalized text, splits it using
the document's chunking configuration, embeds each chunk with the index's
embedding model, and persists the chunks and vectors.
"""

import asyncio
import hashlib
import json
import logging
import uuid
from typing import Any

from pydantic import ValidationError

from app.core.config import settings
from app.core.exceptions import (
    DocumentChunkingError,
    DocumentExtractionError,
    QueueConfigurationError,
    QueueDeleteError,
    QueueReceiveError,
)
from app.db.session import async_session_factory
from app.schemas.ingest import ChunkingConfiguration
from app.services import (
    chunk_service,
    chunking_service,
    document_service,
    embedding_service,
    extraction_service,
    queue_service,
    storage_service,
)

logger = logging.getLogger(__name__)

ERROR_BACKOFF_SECONDS = 5.0


def _parse_document_id(body: Any) -> uuid.UUID | None:
    """Parse ``{"document_id": "<uuid>"}`` from an SQS message body."""
    try:
        payload = json.loads(body) if isinstance(body, (str, bytes)) else body
        if not isinstance(payload, dict):
            return None
        return uuid.UUID(str(payload["document_id"]))
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


async def _acknowledge(receipt_handle: str | None, message_id: str | None) -> None:
    """Delete a consumed message, logging failures instead of raising."""
    if not receipt_handle:
        logger.warning(
            "Cannot acknowledge SQS message without a receipt handle "
            "message_id=%s",
            message_id,
        )
        return

    try:
        await queue_service.delete_message(receipt_handle)
    except (QueueConfigurationError, QueueDeleteError):
        logger.exception(
            "Failed to acknowledge SQS message; it may be redelivered "
            "message_id=%s",
            message_id,
        )


async def _handle_processing_failure(
    *,
    document_id: uuid.UUID,
    message_id: str | None,
    receipt_handle: str | None,
    exc: Exception,
) -> None:
    """Record a failure and either leave the message for retry or acknowledge."""
    error_message = (str(exc).strip() or type(exc).__name__)[:1000]
    logger.warning(
        "Document processing failed document_id=%s error=%s message_id=%s",
        document_id,
        error_message,
        message_id,
    )

    try:
        async with async_session_factory() as db:
            failure = await document_service.record_document_failure(
                db,
                document_id=document_id,
                error_message=error_message,
            )
    except Exception:
        logger.exception(
            "Failed to record document failure; leaving message for retry "
            "document_id=%s message_id=%s",
            document_id,
            message_id,
        )
        return

    if failure.outcome == "failed":
        logger.error(
            "Marked document failed after %s attempts document_id=%s "
            "message_id=%s",
            failure.attempts,
            document_id,
            message_id,
        )
        await _acknowledge(receipt_handle, message_id)
    elif failure.outcome == "retry":
        logger.info(
            "Document queued for retry document_id=%s attempts=%s/%s "
            "message_id=%s",
            document_id,
            failure.attempts,
            settings.max_ingest_attempts,
            message_id,
        )
        # Do not acknowledge: SQS redelivers after the visibility timeout.
    else:
        logger.warning(
            "Could not record failure because document is not processing "
            "document_id=%s status=%s message_id=%s",
            document_id,
            failure.status,
            message_id,
        )
        await _acknowledge(receipt_handle, message_id)


def _load_chunking_configuration(
    claim: document_service.ProcessingClaim,
) -> ChunkingConfiguration:
    """Parse the resolved chunking configuration stored on the document."""
    try:
        config = ChunkingConfiguration.model_validate(
            claim.chunking_configuration or {}
        )
    except ValidationError as exc:
        raise DocumentChunkingError(
            "Stored chunking configuration is invalid."
        ) from exc
    if (
        config.chunking_strategy is None
        or config.chunk_size is None
        or config.chunk_overlap is None
    ):
        raise DocumentChunkingError(
            "Stored chunking configuration is incomplete."
        )
    return config


def _log_chunks(
    *,
    claim: document_service.ProcessingClaim,
    result: chunking_service.ChunkingResult,
    vectors: list[list[float]],
    message_id: str | None,
) -> None:
    """Log the produced chunks and their embedding sizes."""
    logger.info(
        "Chunked and embedded document document_id=%s filename=%s "
        "strategy=%s chunk_size=%d chunk_overlap=%d chunks=%d "
        "embedding_model=%s embedding_dimensions=%d message_id=%s",
        claim.document_id,
        claim.filename,
        result.strategy,
        result.chunk_size,
        result.chunk_overlap,
        len(result.chunks),
        claim.embedding_model,
        claim.embedding_dimensions,
        message_id,
    )
    for chunk, vector in zip(result.chunks, vectors):
        preview = " ".join(chunk.text.split())[:120]
        logger.info(
            "Chunk document_id=%s chunk_index=%d page=%s chars=%d "
            "start=%d end=%d embedding_dimensions=%d preview=%r",
            claim.document_id,
            chunk.chunk_index,
            chunk.page_number,
            chunk.char_count,
            chunk.start_index,
            chunk.end_index,
            len(vector),
            preview,
        )
        logger.debug(
            "Chunk text document_id=%s chunk_index=%d text=%s",
            claim.document_id,
            chunk.chunk_index,
            chunk.text,
        )


async def process_message(message: dict[str, Any]) -> None:
    """Handle one SQS message: mark processing, download, and extract text."""
    message_id = message.get("MessageId")
    receipt_handle = message.get("ReceiptHandle")
    body = message.get("Body")

    logger.info(
        "Consumed SQS message message_id=%s body=%s",
        message_id,
        body,
    )

    document_id = _parse_document_id(body)
    if document_id is None:
        logger.warning(
            "Discarding malformed SQS message message_id=%s",
            message_id,
        )
        await _acknowledge(receipt_handle, message_id)
        return

    try:
        async with async_session_factory() as db:
            claim = await document_service.mark_document_processing(
                db,
                document_id=document_id,
            )
    except Exception:
        logger.exception(
            "Failed to mark document processing; leaving message for retry "
            "document_id=%s message_id=%s",
            document_id,
            message_id,
        )
        return

    if claim.outcome == "not_found":
        logger.warning(
            "Document not found; discarding message document_id=%s "
            "message_id=%s",
            claim.document_id,
            message_id,
        )
        await _acknowledge(receipt_handle, message_id)
        return

    if claim.outcome == "max_attempts":
        logger.warning(
            "Skipping document that reached max attempts document_id=%s "
            "attempts=%s message_id=%s",
            claim.document_id,
            claim.attempts,
            message_id,
        )
        await _acknowledge(receipt_handle, message_id)
        return

    if claim.outcome != "processing":
        logger.info(
            "Skipping document that is not queued document_id=%s status=%s "
            "message_id=%s",
            claim.document_id,
            claim.current_status,
            message_id,
        )
        await _acknowledge(receipt_handle, message_id)
        return

    logger.info(
        "Marked document processing document_id=%s filename=%s "
        "attempt=%s message_id=%s",
        claim.document_id,
        claim.filename,
        claim.attempts,
        message_id,
    )

    try:
        content = await storage_service.download_object(claim.s3_uri or "")
        actual_sha256 = hashlib.sha256(content).hexdigest()
        if actual_sha256 != claim.sha256:
            raise DocumentExtractionError(
                "Downloaded file checksum does not match stored sha256."
            )
        extracted = await asyncio.to_thread(
            extraction_service.extract_document,
            content,
            filename=claim.filename or "",
        )
    except Exception as exc:
        await _handle_processing_failure(
            document_id=claim.document_id,
            message_id=message_id,
            receipt_handle=receipt_handle,
            exc=exc,
        )
        return

    logger.info(
        "Extracted document document_id=%s filename=%s pages=%d chars=%d "
        "message_id=%s",
        claim.document_id,
        claim.filename,
        extracted.page_count,
        extracted.char_count,
        message_id,
    )

    try:
        if not claim.embedding_model or not claim.embedding_dimensions:
            raise DocumentChunkingError(
                "Index embedding configuration is missing."
            )
        chunking_config = _load_chunking_configuration(claim)
        chunk_result = await asyncio.to_thread(
            chunking_service.chunk_document,
            extracted,
            chunking_config,
            embedding_model=claim.embedding_model,
            embedding_dimensions=claim.embedding_dimensions,
        )
        if not chunk_result.chunks:
            raise DocumentChunkingError("Document produced no chunks.")
        vectors = await embedding_service.embed_texts(
            [chunk.text for chunk in chunk_result.chunks],
            model=claim.embedding_model,
            dimensions=claim.embedding_dimensions,
        )
    except Exception as exc:
        await _handle_processing_failure(
            document_id=claim.document_id,
            message_id=message_id,
            receipt_handle=receipt_handle,
            exc=exc,
        )
        return

    _log_chunks(
        claim=claim,
        result=chunk_result,
        vectors=vectors,
        message_id=message_id,
    )

    try:
        if claim.index_id is None:
            raise DocumentChunkingError("Document index reference is missing.")
        async with async_session_factory() as db:
            persisted_chunks = await chunk_service.persist_chunks_and_mark_indexed(
                db,
                document_id=claim.document_id,
                index_id=claim.index_id,
                embedding_dimensions=claim.embedding_dimensions,
                result=chunk_result,
                vectors=vectors,
            )
    except Exception as exc:
        await _handle_processing_failure(
            document_id=claim.document_id,
            message_id=message_id,
            receipt_handle=receipt_handle,
            exc=exc,
        )
        return

    logger.info(
        "Persisted chunks and marked document indexed document_id=%s "
        "chunks=%d message_id=%s",
        claim.document_id,
        persisted_chunks,
        message_id,
    )
    await _acknowledge(receipt_handle, message_id)


async def run_worker() -> None:
    """Poll SQS forever and process each received message."""
    logger.info("Ingestion worker started; polling SQS")
    while True:
        try:
            messages = await queue_service.receive_messages()
        except QueueConfigurationError:
            logger.exception(
                "SQS configuration error; retrying in %.0f seconds",
                ERROR_BACKOFF_SECONDS,
            )
            await asyncio.sleep(ERROR_BACKOFF_SECONDS)
            continue
        except QueueReceiveError:
            logger.exception(
                "Failed to receive SQS messages; retrying in %.0f seconds",
                ERROR_BACKOFF_SECONDS,
            )
            await asyncio.sleep(ERROR_BACKOFF_SECONDS)
            continue

        for message in messages:
            try:
                await process_message(message)
            except Exception:
                logger.exception(
                    "Unexpected error while processing SQS message; "
                    "leaving it for retry"
                )
