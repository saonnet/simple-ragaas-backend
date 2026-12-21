"""Business logic for persisted document records."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import case, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    DocumentAlreadyExistsError,
    DocumentLimitExceededError,
    DocumentNotFoundError,
)
from app.models.chunk import Chunk
from app.models.document import Document
from app.models.index import Index


@dataclass(frozen=True)
class DocumentRecord:
    """A document together with the name of the index it belongs to."""

    document: Document
    index_name: str


@dataclass(frozen=True)
class ProcessingClaim:
    """Outcome of trying to move a document into processing."""

    outcome: Literal[
        "processing",
        "not_queued",
        "max_attempts",
        "not_found",
    ]
    document_id: uuid.UUID
    index_id: uuid.UUID | None = None
    attempts: int | None = None
    filename: str | None = None
    s3_uri: str | None = None
    sha256: str | None = None
    chunking_configuration: dict[str, Any] | None = None
    embedding_model: str | None = None
    embedding_dimensions: int | None = None
    current_status: str | None = None


@dataclass(frozen=True)
class ProcessingFailure:
    """Outcome of recording a processing failure."""

    outcome: Literal["retry", "failed", "not_processing"]
    document_id: uuid.UUID
    attempts: int | None = None
    status: str | None = None


async def document_exists(
    db: AsyncSession,
    *,
    index_id: uuid.UUID,
    sha256: str,
) -> bool:
    """Return whether an index already has a document with this content hash."""
    document_id = await db.scalar(
        select(Document.id).where(
            Document.index_id == index_id,
            Document.sha256 == sha256,
        )
    )
    return document_id is not None


async def create_queued_document(
    db: AsyncSession,
    *,
    index_id: uuid.UUID,
    user_id: int,
    filename: str,
    content_type: str,
    size_bytes: int,
    s3_uri: str,
    sha256: str,
    chunking_configuration: dict,
    max_documents: int,
) -> Document:
    """Persist a queued document and increment the index document count.

    The count increment and document insert happen in one transaction. The
    increment is conditional on the index being below ``max_documents`` so
    concurrent requests cannot exceed the cap.
    """
    result = await db.execute(
        update(Index)
        .where(
            Index.id == index_id,
            Index.document_count < max_documents,
        )
        .values(document_count=Index.document_count + 1)
        .returning(Index.document_count)
    )
    if result.scalar_one_or_none() is None:
        await db.rollback()
        raise DocumentLimitExceededError(
            f"Index already has the maximum of {max_documents} documents."
        )

    document = Document(
        index_id=index_id,
        user_id=user_id,
        filename=filename,
        content_type=content_type,
        size_bytes=size_bytes,
        s3_uri=s3_uri,
        sha256=sha256,
        chunking_configuration=chunking_configuration,
        status="queued",
    )
    db.add(document)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise DocumentAlreadyExistsError(
            "Document with identical content already exists in this index."
        ) from exc
    await db.refresh(document)
    return document


async def get_document_for_user(
    db: AsyncSession,
    *,
    user_id: int,
    document_id: uuid.UUID,
) -> DocumentRecord:
    """Return an owned document and its index name.

    Raises:
        DocumentNotFoundError: If no document with this ID belongs to the user.
    """
    row = (
        await db.execute(
            select(Document, Index.name)
            .join(Index, Index.id == Document.index_id)
            .where(
                Document.id == document_id,
                Document.user_id == user_id,
                Index.user_id == user_id,
            )
        )
    ).first()
    if row is None:
        raise DocumentNotFoundError("Document not found.")
    document, index_name = row
    return DocumentRecord(document=document, index_name=index_name)


async def mark_document_processing(
    db: AsyncSession,
    *,
    document_id: uuid.UUID,
) -> ProcessingClaim:
    """Atomically move a queued document to processing and count the attempt.

    Only a document currently in ``queued`` and below the configured maximum
    number of attempts is transitioned. Documents that are already processing,
    indexed, failed, or out of attempts are left unchanged.
    """
    max_attempts = settings.max_ingest_attempts
    result = await db.execute(
        update(Document)
        .where(
            Document.id == document_id,
            Document.status == "queued",
            Document.attempts < max_attempts,
        )
        .values(
            status="processing",
            attempts=Document.attempts + 1,
            error_message=None,
            updated_at=datetime.now(timezone.utc),
        )
        .returning(
            Document.attempts,
            Document.filename,
            Document.s3_uri,
            Document.sha256,
        )
    )
    row = result.first()
    if row is not None:
        attempts, filename, s3_uri, sha256 = row
        processing_config = (
            await db.execute(
                select(
                    Document.index_id,
                    Document.chunking_configuration,
                    Index.embedding_model,
                    Index.embedding_dimensions,
                )
                .join(Index, Index.id == Document.index_id)
                .where(Document.id == document_id)
            )
        ).first()
        await db.commit()
        (
            index_id,
            chunking_configuration,
            embedding_model,
            embedding_dimensions,
        ) = (
            processing_config
            if processing_config is not None
            else (None, None, None, None)
        )
        return ProcessingClaim(
            outcome="processing",
            document_id=document_id,
            index_id=index_id,
            attempts=attempts,
            filename=filename,
            s3_uri=s3_uri,
            sha256=sha256,
            chunking_configuration=chunking_configuration,
            embedding_model=embedding_model,
            embedding_dimensions=embedding_dimensions,
        )

    current = (
        await db.execute(
            select(Document.status, Document.attempts).where(
                Document.id == document_id
            )
        )
    ).first()
    await db.commit()
    if current is None:
        return ProcessingClaim(outcome="not_found", document_id=document_id)
    current_status, attempts = current
    if current_status == "queued" and attempts >= max_attempts:
        return ProcessingClaim(
            outcome="max_attempts",
            document_id=document_id,
            attempts=attempts,
            current_status=current_status,
        )
    return ProcessingClaim(
        outcome="not_queued",
        document_id=document_id,
        attempts=attempts,
        current_status=current_status,
    )


async def record_document_failure(
    db: AsyncSession,
    *,
    document_id: uuid.UUID,
    error_message: str,
) -> ProcessingFailure:
    """Record a processing failure and queue a retry or mark the document failed.

    A processing document below the configured attempt limit returns to
    ``queued`` so SQS redelivery can retry it. Once the attempt limit is
    reached, the document becomes ``failed``.
    """
    max_attempts = settings.max_ingest_attempts
    result = await db.execute(
        update(Document)
        .where(
            Document.id == document_id,
            Document.status == "processing",
        )
        .values(
            status=case(
                (Document.attempts >= max_attempts, "failed"),
                else_="queued",
            ),
            error_message=error_message,
            updated_at=datetime.now(timezone.utc),
        )
        .returning(Document.status, Document.attempts)
    )
    row = result.first()
    if row is not None:
        await db.execute(
            delete(Chunk).where(Chunk.document_id == document_id)
        )
    await db.commit()
    if row is None:
        return ProcessingFailure(
            outcome="not_processing",
            document_id=document_id,
        )
    status, attempts = row
    return ProcessingFailure(
        outcome="failed" if status == "failed" else "retry",
        document_id=document_id,
        attempts=attempts,
        status=status,
    )
