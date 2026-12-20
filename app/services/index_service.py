"""Business logic for index creation and management."""

import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import VALID_EMBEDDING_MODELS, settings
from app.core.exceptions import (
    IndexAlreadyExistsError,
    IndexNotFoundError,
    InvalidEmbeddingConfigurationError,
    InvalidIndexNameError,
)
from app.models.index import Index
from app.schemas.index import IndexCreateRequest
from app.services import storage_service

INDEX_NAME_PATTERN = re.compile(r"^[a-z0-9_-]+$")
MAX_INDEX_NAME_LENGTH = 64


def validate_index_name(index_name: str | None) -> str:
    """Return a normalized index name or raise a client-facing error."""
    if index_name is None:
        raise InvalidIndexNameError("index_name is required.")

    name = index_name.strip()
    if not name:
        raise InvalidIndexNameError("index_name is required.")
    if len(name) > MAX_INDEX_NAME_LENGTH:
        raise InvalidIndexNameError(
            f"index_name must be at most {MAX_INDEX_NAME_LENGTH} characters."
        )
    if not INDEX_NAME_PATTERN.fullmatch(name):
        raise InvalidIndexNameError(
            "index_name may only contain lowercase letters, digits, dashes, "
            "and underscores."
        )
    return name


def resolve_embedding_configuration(
    embedding_model: str | None,
    embedding_dimensions: int | None,
) -> tuple[str, int]:
    """Resolve and validate the effective embedding model and dimension."""
    model = (embedding_model or settings.default_embedding_model).strip()
    dimensions = (
        embedding_dimensions
        if embedding_dimensions is not None
        else settings.default_embedding_dimensions
    )

    if not model:
        raise InvalidEmbeddingConfigurationError(
            "embedding_model is required and no default is configured."
        )
    if model not in VALID_EMBEDDING_MODELS:
        raise InvalidEmbeddingConfigurationError(
            f"Invalid embedding model: {model}."
        )
    if dimensions is None:
        raise InvalidEmbeddingConfigurationError(
            "embedding_dimensions is required and no default is configured."
        )
    if dimensions not in VALID_EMBEDDING_MODELS[model]:
        raise InvalidEmbeddingConfigurationError(
            f"Invalid embedding_dimensions {dimensions} for model {model}."
        )
    return model, dimensions


async def create_index(
    db: AsyncSession,
    *,
    user_id: int,
    payload: IndexCreateRequest,
) -> Index:
    """Create a user's index with a validated embedding configuration."""
    name = validate_index_name(payload.index_name)
    model, dimensions = resolve_embedding_configuration(
        payload.embedding_model,
        payload.embedding_dimensions,
    )

    existing = await db.scalar(
        select(Index).where(Index.user_id == user_id, Index.name == name)
    )
    if existing is not None:
        raise IndexAlreadyExistsError("Index already exists.")

    index = Index(
        user_id=user_id,
        name=name,
        embedding_model=model,
        embedding_dimensions=dimensions,
    )
    db.add(index)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise IndexAlreadyExistsError("Index already exists.") from exc
    await db.refresh(index)
    return index


async def get_index(
    db: AsyncSession,
    *,
    user_id: int,
    index_name: str | None,
) -> Index:
    """Return one of the user's indexes or raise if it does not exist."""
    name = validate_index_name(index_name)
    index = await db.scalar(
        select(Index).where(Index.user_id == user_id, Index.name == name)
    )
    if index is None:
        raise IndexNotFoundError("Index does not exist.")
    return index


async def delete_index(
    db: AsyncSession,
    *,
    user_id: int,
    index_name: str | None,
) -> None:
    """Delete one of the user's indexes and its stored S3 objects."""
    index = await get_index(db, user_id=user_id, index_name=index_name)
    await storage_service.delete_index_objects(user_id=user_id, index=index.name)
    await db.delete(index)
    await db.commit()
