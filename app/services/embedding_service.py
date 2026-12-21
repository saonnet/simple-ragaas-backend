"""Generate text embeddings with OpenAI.

Each index stores its embedding model and output dimensions, so the worker
embeds chunks with the same model/dimensions used for retrieval. OpenAI's
embeddings API is synchronous, so the public async wrapper runs the blocking
calls in a worker thread.
"""

import asyncio
from functools import lru_cache
from typing import Any

from openai import (
    APIConnectionError,
    APIError,
    AuthenticationError,
    BadRequestError,
    OpenAI,
    PermissionDeniedError,
    RateLimitError,
)

from app.core.config import VALID_EMBEDDING_MODELS, settings
from app.core.exceptions import EmbeddingConfigurationError, EmbeddingError

# Keep individual requests small enough to stay well within OpenAI's limits.
DEFAULT_OPENAI_BATCH_SIZE = 128


@lru_cache(maxsize=1)
def _get_client() -> OpenAI:
    """Create and cache an OpenAI client from settings."""
    api_key = (
        settings.openai_api_key.get_secret_value().strip()
        if settings.openai_api_key
        else ""
    )
    if not api_key:
        raise EmbeddingConfigurationError(
            "OPENAI_API_KEY is not configured."
        )

    kwargs: dict[str, Any] = {"api_key": api_key}
    base_url = (settings.openai_base_url or "").strip()
    if base_url:
        kwargs["base_url"] = base_url
    if settings.openai_timeout_seconds:
        kwargs["timeout"] = settings.openai_timeout_seconds

    try:
        return OpenAI(**kwargs)
    except Exception as exc:
        raise EmbeddingConfigurationError(
            "Failed to initialize the OpenAI client; check your settings."
        ) from exc


def _embed_batch_sync(
    client: Any,
    *,
    model: str,
    dimensions: int,
    texts: list[str],
) -> list[list[float]]:
    """Embed one batch of texts and return vectors in input order."""
    response = client.embeddings.create(
        model=model,
        input=texts,
        dimensions=dimensions,
        encoding_format="float",
    )
    ordered = sorted(response.data, key=lambda item: item.index)
    return [item.embedding for item in ordered]


def _validate_vectors(
    vectors: list[list[float]],
    *,
    expected_count: int,
    dimensions: int,
) -> None:
    """Ensure the provider returned one correctly sized vector per input."""
    if len(vectors) != expected_count:
        raise EmbeddingError(
            f"Embedding provider returned {len(vectors)} vectors for "
            f"{expected_count} inputs."
        )
    for vector in vectors:
        if len(vector) != dimensions:
            raise EmbeddingError(
                f"Embedding provider returned a vector of length {len(vector)} "
                f"but {dimensions} dimensions were requested."
            )


def embed_texts_sync(
    texts: list[str],
    *,
    model: str,
    dimensions: int,
) -> list[list[float]]:
    """Embed a list of texts synchronously using OpenAI.

    Raises:
        EmbeddingConfigurationError: If settings, model, or dimensions are
            unsupported.
        EmbeddingError: If the provider call fails or returns invalid vectors.
    """
    if not texts:
        return []
    if dimensions <= 0:
        raise EmbeddingConfigurationError(
            "Embedding dimensions must be a positive integer."
        )

    valid_dimensions = VALID_EMBEDDING_MODELS.get(model)
    if valid_dimensions is None:
        raise EmbeddingConfigurationError(
            f"Unsupported embedding model: {model}."
        )
    if dimensions not in valid_dimensions:
        raise EmbeddingConfigurationError(
            f"Invalid embedding dimensions {dimensions} for model {model}."
        )

    client = _get_client()
    batch_size = settings.openai_max_batch_size or DEFAULT_OPENAI_BATCH_SIZE
    vectors: list[list[float]] = []
    try:
        for start in range(0, len(texts), batch_size):
            vectors.extend(
                _embed_batch_sync(
                    client,
                    model=model,
                    dimensions=dimensions,
                    texts=texts[start : start + batch_size],
                )
            )
    except (EmbeddingConfigurationError, EmbeddingError):
        raise
    except (AuthenticationError, PermissionDeniedError) as exc:
        raise EmbeddingConfigurationError(
            "OpenAI rejected the API key; check OPENAI_API_KEY."
        ) from exc
    except RateLimitError as exc:
        code = getattr(exc, "code", None)
        message = (getattr(exc, "message", None) or str(exc)).strip()
        if code in {"insufficient_quota", "credit_balance_exhausted"} or (
            "no credits" in message.lower()
        ):
            raise EmbeddingError(
                "OpenAI account has no credits remaining; add credits at "
                "https://platform.openai.com/settings/organization/billing/. "
                f"({message})"
            ) from exc
        raise EmbeddingError(
            f"OpenAI rate limit exceeded while generating embeddings: {message}"
        ) from exc
    except APIConnectionError as exc:
        raise EmbeddingError(
            "Could not reach OpenAI while generating embeddings."
        ) from exc
    except BadRequestError as exc:
        raise EmbeddingError(
            f"OpenAI rejected the embedding request: {exc}"
        ) from exc
    except APIError as exc:
        raise EmbeddingError(
            f"OpenAI embedding request failed: {exc}"
        ) from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise EmbeddingError(
            "Failed to generate embeddings with OpenAI."
        ) from exc

    _validate_vectors(
        vectors,
        expected_count=len(texts),
        dimensions=dimensions,
    )
    return vectors


async def embed_texts(
    texts: list[str],
    *,
    model: str,
    dimensions: int,
) -> list[list[float]]:
    """Embed texts without blocking the event loop."""
    if not texts:
        return []
    return await asyncio.to_thread(
        embed_texts_sync,
        texts,
        model=model,
        dimensions=dimensions,
    )
