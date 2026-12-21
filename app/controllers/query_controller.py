"""HTTP controller for retrieval queries."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies import get_current_user
from app.core.exceptions import (
    EmbeddingConfigurationError,
    EmbeddingError,
    IndexNotFoundError,
    InvalidIndexNameError,
)
from app.db.session import get_db
from app.models.user import User
from app.schemas.query import QueryRequest, QueryResponse, QueryResult
from app.services import query_service

router = APIRouter(tags=["query"])


@router.post(
    "/retrieve",
    response_model=QueryResponse,
    status_code=status.HTTP_200_OK,
)
async def query_index(
    payload: QueryRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> QueryResponse:
    try:
        result = await query_service.search_index(
            db,
            user_id=current_user.id,
            index_name=payload.index,
            query=payload.query,
            top_k=payload.top_k,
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
    except EmbeddingConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except EmbeddingError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal Server Error",
        ) from exc

    return QueryResponse(
        index=result.index,
        query=result.query,
        results=[
            QueryResult(
                chunk_id=item.chunk_id,
                document_id=item.document_id,
                filename=item.filename,
                chunk_index=item.chunk_index,
                content=item.content,
                metadata=item.metadata,
                distance=item.distance,
                score=item.score,
            )
            for item in result.results
        ],
    )
