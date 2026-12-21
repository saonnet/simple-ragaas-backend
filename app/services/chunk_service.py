"""Persist document chunks and their embeddings."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ChunkPersistenceError
from app.models.chunk import Chunk
from app.models.document import Document
from app.models.index import Index
from app.services.chunking_service import ChunkingResult, DocumentChunk

# Namespace used to derive deterministic chunk IDs from (document, index).
CHUNK_ID_NAMESPACE = uuid.UUID("6b3a6f3e-6f5a-4f5e-9d7a-2f1d6c8b9a10")


def _chunk_id(document_id: uuid.UUID, chunk_index: int) -> uuid.UUID:
    """Return the deterministic UUID for a chunk of a document."""
    return uuid.uuid5(
        CHUNK_ID_NAMESPACE,
        f"{document_id}:{chunk_index}",
    )


def _build_metadata(chunk: DocumentChunk) -> dict:
    """Return citation metadata stored alongside a chunk."""
    return {
        "page_number": chunk.page_number,
        "char_count": chunk.char_count,
        "start_index": chunk.start_index,
        "end_index": chunk.end_index,
    }


async def persist_chunks_and_mark_indexed(
    db: AsyncSession,
    *,
    document_id: uuid.UUID,
    index_id: uuid.UUID,
    embedding_dimensions: int,
    result: ChunkingResult,
    vectors: list[list[float]],
) -> int:
    """Persist all chunks and mark the document indexed in one transaction.

    Existing chunks for the document are replaced so reprocessing is
    idempotent. If any validation, insert, or status update fails, the
    transaction is rolled back and no partial chunks remain.

    Raises:
        ChunkPersistenceError: If the chunk/vector data or index configuration
            is invalid, or the document is no longer processing.
    """
    if not result.chunks:
        raise ChunkPersistenceError("Document produced no chunks to persist.")
    if len(result.chunks) != len(vectors):
        raise ChunkPersistenceError(
            "Chunk and embedding counts do not match."
        )

    for chunk, vector in zip(result.chunks, vectors):
        if len(vector) != embedding_dimensions:
            raise ChunkPersistenceError(
                f"Chunk {chunk.chunk_index} has {len(vector)} dimensions but "
                f"the index expects {embedding_dimensions}."
            )

    index_dimensions = await db.scalar(
        select(Index.embedding_dimensions).where(Index.id == index_id)
    )
    if index_dimensions is None:
        raise ChunkPersistenceError("Owning index no longer exists.")
    if index_dimensions != embedding_dimensions:
        raise ChunkPersistenceError(
            f"Index expects {index_dimensions} dimensions but chunks were "
            f"embedded with {embedding_dimensions}."
        )

    try:
        updated = await db.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.index_id == index_id,
                Document.status == "processing",
            )
            .values(
                status="indexed",
                chunk_count=len(result.chunks),
                error_message=None,
                updated_at=datetime.now(timezone.utc),
            )
            .returning(Document.id)
        )
        if updated.scalar_one_or_none() is None:
            await db.rollback()
            raise ChunkPersistenceError(
                "Document is no longer processing; chunks were not persisted."
            )

        await db.execute(
            delete(Chunk).where(Chunk.document_id == document_id)
        )
        db.add_all(
            [
                Chunk(
                    id=_chunk_id(document_id, chunk.chunk_index),
                    index_id=index_id,
                    document_id=document_id,
                    chunk_index=chunk.chunk_index,
                    content=chunk.text,
                    # Chunk sizes are measured with the character tokenizer,
                    # so the token count is the chunk's character count.
                    token_count=chunk.char_count,
                    chunk_metadata=_build_metadata(chunk),
                    embedding=vector,
                    embedding_dimensions=embedding_dimensions,
                )
                for chunk, vector in zip(result.chunks, vectors)
            ]
        )
        await db.commit()
    except ChunkPersistenceError:
        raise
    except Exception as exc:
        await db.rollback()
        raise ChunkPersistenceError("Failed to persist chunks.") from exc

    return len(result.chunks)
