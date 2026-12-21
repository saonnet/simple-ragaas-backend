"""Semantic retrieval over persisted document chunks."""

import uuid
from dataclasses import dataclass
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import Float, cast, literal, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import VALID_EMBEDDING_MODELS
from app.core.exceptions import EmbeddingConfigurationError, EmbeddingError
from app.models.chunk import Chunk
from app.models.document import Document
from app.services import embedding_service, index_service


@dataclass(frozen=True)
class RetrievedChunk:
    """One matching chunk returned from an index."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    chunk_index: int
    content: str
    metadata: dict[str, Any]
    distance: float
    score: float


@dataclass(frozen=True)
class QueryResult:
    """Results of searching one index."""

    index: str
    query: str
    results: list[RetrievedChunk]


async def search_index(
    db: AsyncSession,
    *,
    user_id: int,
    index_name: str,
    query: str,
    top_k: int,
) -> QueryResult:
    """Embed a query and return the nearest chunks from an owned index.

    The query is embedded with the index's configured model and dimensions.
    Search is restricted to chunks belonging to the index and to documents
    that are fully indexed. Only an indexed dimension is interpolated into
    the pgvector cast; the dimension comes from the validated index row.
    """
    index = await index_service.get_index(
        db,
        user_id=user_id,
        index_name=index_name,
    )
    dimensions = index.embedding_dimensions
    valid_dimensions = VALID_EMBEDDING_MODELS.get(index.embedding_model)
    if valid_dimensions is None or dimensions not in valid_dimensions:
        raise EmbeddingConfigurationError(
            "Index uses an unsupported embedding configuration; recreate the "
            "index with a supported model and dimension."
        )

    vectors = await embedding_service.embed_texts(
        [query],
        model=index.embedding_model,
        dimensions=dimensions,
    )
    if len(vectors) != 1 or len(vectors[0]) != dimensions:
        raise EmbeddingError(
            "Embedding provider returned an invalid query vector."
        )
    query_vector = vectors[0]

    # Use the per-dimension partial HNSW index and keep scanning past the
    # index_id post-filter until top_k matching rows are found.
    await db.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))

    embedding_vector = cast(Chunk.embedding, Vector(dimensions))
    distance = embedding_vector.op("<=>", return_type=Float)(
        cast(literal(query_vector, type_=Vector(dimensions)), Vector(dimensions))
    )
    statement = (
        select(
            Chunk.id,
            Chunk.document_id,
            Document.filename,
            Chunk.chunk_index,
            Chunk.content,
            Chunk.chunk_metadata,
            distance.label("distance"),
        )
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.index_id == index.id,
            Chunk.embedding_dimensions == dimensions,
            Document.status == "indexed",
        )
        .order_by(distance)
        .limit(top_k)
    )
    rows = (await db.execute(statement)).all()

    results = [
        RetrievedChunk(
            chunk_id=row.id,
            document_id=row.document_id,
            filename=row.filename,
            chunk_index=row.chunk_index,
            content=row.content,
            metadata=row.chunk_metadata,
            distance=float(row.distance),
            score=1.0 - float(row.distance),
        )
        for row in rows
    ]
    return QueryResult(
        index=index.name,
        query=query,
        results=results,
    )
