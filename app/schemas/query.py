"""Pydantic request and response schemas for retrieval queries."""

import uuid
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class QueryRequest(BaseModel):
    """Payload for a semantic retrieval query against one index."""

    model_config = ConfigDict(extra="forbid")

    index: str = Field(
        min_length=1,
        max_length=64,
        description="Name of the index to search.",
    )
    query: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=8000,
        ),
    ] = Field(description="Natural-language query text to embed and search.")
    top_k: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Maximum number of chunks to return.",
    )


class QueryResult(BaseModel):
    """One retrieved chunk with its citation metadata and score."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    chunk_index: int
    content: str
    metadata: dict[str, Any]
    distance: float
    score: float


class QueryResponse(BaseModel):
    """Response returned by the retrieval endpoint."""

    index: str
    query: str
    results: list[QueryResult]
