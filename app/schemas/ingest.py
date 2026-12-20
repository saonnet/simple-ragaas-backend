"""Schemas for the document ingestion API."""

import json
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)


class ChunkingConfiguration(BaseModel):
    """Optional chunking settings applied when the document is split."""

    model_config = ConfigDict(extra="forbid")

    chunking_strategy: str | None = Field(
        default=None,
        description="Name of the chunking strategy to use.",
    )
    chunk_overlap: int | None = Field(
        default=None,
        ge=0,
        description="Number of characters that overlap between adjacent chunks.",
    )
    chunk_size: int | None = Field(
        default=None,
        gt=0,
        description="Size of each chunk.",
    )
    recursive_chunking_delimiters: list[str] | None = Field(
        default=None,
        description="Delimiter list used for recursive chunking.",
    )


class IngestMetadata(BaseModel):
    """Non-file fields of an ingestion request.

    Sent as regular multipart form fields alongside the uploaded file;
    FastAPI collects them into this model.
    """

    index: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=64,
            pattern=r"^[a-z0-9_-]+$",
        ),
    ] = Field(
        description=(
            "Name of the index to ingest into; unique per user and limited to "
            "lowercase letters, numbers, underscores, and hyphens."
        ),
    )
    chunking_configuration: ChunkingConfiguration | None = Field(
        default=None,
        description="Optional JSON-encoded chunking configuration.",
    )
    embedding_model: str | None = Field(
        default=None,
        description="Optional name of the embedding model to use.",
    )

    @field_validator("chunking_configuration", mode="before")
    @classmethod
    def _parse_chunking_configuration(cls, value: object) -> object:
        """Parse the JSON string form value into a dict for the nested model.

        Blank strings are treated as not provided. Non-string values are
        returned unchanged for normal Pydantic validation.

        Raises:
            ValueError: If the string is not valid JSON.
        """
        if not isinstance(value, str):
            return value

        if not value.strip():
            return None

        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(
                "chunking_configuration must be a valid JSON object"
            ) from exc

    @field_validator("embedding_model", mode="before")
    @classmethod
    def _validate_embedding_model(cls, value: object) -> object:
        """Trim the optional embedding model name and reject blank values.

        Raises:
            ValueError: If the provided value is empty or whitespace only.
        """
        if not isinstance(value, str):
            return value

        stripped = value.strip()
        if not stripped:
            raise ValueError("embedding_model must not be empty when provided")
        return stripped


class IngestResponse(BaseModel):
    """Response returned when a document passes ingest validation."""

    message: str = Field(description="Human-readable ingestion status message.")
    filename: str = Field(description="Filename of the accepted document.")
    index: str = Field(description="Index the document was accepted for.")
    size_in_bytes: int = Field(description="Size of the uploaded file in bytes.")
    sha256: str = Field(
        description="Hex-encoded SHA-256 digest of the uploaded file.",
    )
    s3_uri: str = Field(
        description="AWS S3 URI where the file was stored.",
    )
