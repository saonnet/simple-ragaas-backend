"""Generate text embeddings with Amazon Bedrock.

Each index stores its embedding model and output dimensions, so the worker
embeds chunks with the same model/dimensions used for retrieval. Only Amazon
Titan Text Embeddings V2 is supported. Bedrock's ``InvokeModel`` API is
synchronous, so the public async wrapper runs the blocking calls in a worker
thread.
"""

import asyncio
import json
from functools import lru_cache
from typing import Any

import boto3
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    NoRegionError,
    PartialCredentialsError,
)

from app.core.config import settings
from app.core.exceptions import EmbeddingConfigurationError, EmbeddingError

TITAN_MODEL_PREFIX = "amazon.titan-embed"


@lru_cache(maxsize=1)
def _get_client():
    """Create and cache a Bedrock Runtime client from settings or AWS chain."""
    kwargs: dict[str, str] = {}
    try:
        region = (settings.aws_region or "").strip()
        if region:
            kwargs["region_name"] = region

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
                raise EmbeddingConfigurationError(
                    "Both AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY must be "
                    "set together."
                )
            kwargs["aws_access_key_id"] = access_key_id
            kwargs["aws_secret_access_key"] = secret_access_key
            if session_token:
                kwargs["aws_session_token"] = session_token

        return boto3.client("bedrock-runtime", **kwargs)
    except EmbeddingConfigurationError:
        raise
    except Exception as exc:
        raise EmbeddingConfigurationError(
            "Failed to initialize the AWS Bedrock Runtime client; check your "
            "AWS credentials and settings."
        ) from exc


def _read_response_body(response: dict[str, Any]) -> dict[str, Any]:
    """Decode the JSON body of a Bedrock ``invoke_model`` response."""
    body = response["body"]
    try:
        return json.loads(body.read())
    finally:
        body.close()


def _invoke_model(
    client: Any,
    *,
    model: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Call Bedrock ``invoke_model`` and return the decoded response body."""
    response = client.invoke_model(
        modelId=model,
        body=json.dumps(body),
        accept="application/json",
        contentType="application/json",
    )
    return _read_response_body(response)


def _embed_titan_sync(
    client: Any,
    *,
    model: str,
    dimensions: int,
    texts: list[str],
) -> list[list[float]]:
    """Embed texts one by one with an Amazon Titan model.

    Titan Text Embeddings V2 accepts a single ``inputText`` per request.
    """
    vectors: list[list[float]] = []
    for text in texts:
        payload = _invoke_model(
            client,
            model=model,
            body={
                "inputText": text,
                "dimensions": dimensions,
                "normalize": True,
            },
        )
        vectors.append(payload["embedding"])
    return vectors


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
    """Embed a list of texts synchronously using Amazon Titan on Bedrock.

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
    if TITAN_MODEL_PREFIX not in model:
        raise EmbeddingConfigurationError(
            f"Unsupported embedding model: {model}. Only Amazon Titan Text "
            "Embeddings V2 is supported."
        )

    client = _get_client()
    try:
        vectors = _embed_titan_sync(
            client,
            model=model,
            dimensions=dimensions,
            texts=texts,
        )
    except (EmbeddingConfigurationError, EmbeddingError):
        raise
    except (
        NoCredentialsError,
        PartialCredentialsError,
        NoRegionError,
    ) as exc:
        raise EmbeddingConfigurationError(
            "AWS credentials or region are not configured for Bedrock."
        ) from exc
    except ClientError as exc:
        error = exc.response.get("Error", {})
        code = error.get("Code") or "ClientError"
        message = (error.get("Message") or str(exc)).strip()
        raise EmbeddingError(
            f"Failed to generate embeddings with AWS Bedrock "
            f"({code}: {message})."
        ) from exc
    except (
        BotoCoreError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
    ) as exc:
        raise EmbeddingError(
            "Failed to generate embeddings with AWS Bedrock."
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
