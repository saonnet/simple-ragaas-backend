"""Pydantic request and response schemas for index operations."""

from pydantic import BaseModel, Field


class IndexCreateRequest(BaseModel):
    """Payload for creating an index."""

    index_name: str | None = Field(
        default=None,
        description="Unique per-user index name: lowercase letters, digits, - and _.",
    )
    embedding_model: str | None = Field(
        default=None,
        description="Embedding model name; defaults to the configured model.",
    )
    embedding_dimensions: int | None = Field(
        default=None,
        description="Embedding dimension; defaults to the configured dimension.",
    )


class IndexResponse(BaseModel):
    """Public representation of an index."""

    index_name: str
    embedding_model: str
    embedding_dimensions: int
    document_count: int
