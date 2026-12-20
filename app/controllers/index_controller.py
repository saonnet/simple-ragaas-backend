"""HTTP controller for index management endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies import get_current_user
from app.core.exceptions import (
    IndexAlreadyExistsError,
    IndexNotFoundError,
    InvalidEmbeddingConfigurationError,
    InvalidIndexNameError,
    StorageConfigurationError,
    StorageDeleteError,
)
from app.db.session import get_db
from app.models.index import Index
from app.models.user import User
from app.schemas.index import IndexCreateRequest, IndexResponse
from app.services import index_service

router = APIRouter(prefix="/index", tags=["index"])


def _to_response(index: Index) -> IndexResponse:
    return IndexResponse(
        index_name=index.name,
        embedding_model=index.embedding_model,
        embedding_dimensions=index.embedding_dimensions,
        document_count=index.document_count,
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=IndexResponse,
)
async def create_index(
    payload: IndexCreateRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> IndexResponse:
    try:
        index = await index_service.create_index(
            db,
            user_id=current_user.id,
            payload=payload,
        )
    except (
        InvalidIndexNameError,
        InvalidEmbeddingConfigurationError,
        IndexAlreadyExistsError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal Server Error",
        ) from exc
    return _to_response(index)


@router.get("", response_model=IndexResponse)
async def get_index(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    index_name: Annotated[str | None, Query()] = None,
) -> IndexResponse:
    try:
        index = await index_service.get_index(
            db,
            user_id=current_user.id,
            index_name=index_name,
        )
    except InvalidIndexNameError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except IndexNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal Server Error",
        ) from exc
    return _to_response(index)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_index(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    index_name: Annotated[str | None, Query()] = None,
) -> Response:
    try:
        await index_service.delete_index(
            db,
            user_id=current_user.id,
            index_name=index_name,
        )
    except InvalidIndexNameError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except IndexNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except StorageConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except StorageDeleteError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal Server Error",
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
