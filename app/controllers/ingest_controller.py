"""HTTP controller for document ingestion and status endpoints."""

import uuid
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies import get_current_user
from app.core.exceptions import (
    DocumentAlreadyExistsError,
    DocumentLimitExceededError,
    DocumentNotFoundError,
    FileTooLargeError,
    IndexNotFoundError,
    InvalidFileContentError,
    InvalidIndexNameError,
    InvalidRequestError,
    QueueConfigurationError,
    QueuePublishError,
    StorageConfigurationError,
    StorageUploadError,
    UnsupportedFileTypeError,
)
from app.db.session import get_db
from app.models.user import User
from app.schemas.ingest import IngestMetadata, IngestResponse
from app.services import ingest_service

router = APIRouter(
    tags=["ingest"],
    max_body_size=ingest_service.MAX_REQUEST_SIZE,
    form_limits={"max_files": 1, "max_fields": 10},
)


def _format_validation_error(exc: ValidationError) -> str:
    """Return a concise, client-facing validation error message."""
    errors = exc.errors()
    if not errors:
        return "Invalid request data."
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc", ()))
    message = str(first.get("msg", "Invalid value."))
    if message.startswith("Value error, "):
        message = message[len("Value error, ") :]
    return f"{location}: {message}" if location else message


@router.post(
    "/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    file: UploadFile = File(...),
    index: str | None = Form(default=None),
    chunking_configuration: str | None = Form(default=None),
) -> IngestResponse:
    form = await request.form()
    if "embedding_model" in form:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "embedding_model is not accepted; embedding configuration "
                "is set on the index."
            ),
        )

    try:
        metadata = IngestMetadata(
            index=index,
            chunking_configuration=chunking_configuration,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_format_validation_error(exc),
        ) from exc

    filename = file.filename or ""
    content = await file.read(ingest_service.MAX_FILE_SIZE + 1)
    await file.close()

    try:
        result = await ingest_service.ingest_file(
            db,
            filename=filename,
            metadata=metadata,
            content=content,
            user_id=current_user.id,
        )
    except (IndexNotFoundError, InvalidIndexNameError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except DocumentLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except DocumentAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except UnsupportedFileTypeError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=str(exc),
        ) from exc
    except FileTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    except (InvalidFileContentError, InvalidRequestError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except StorageConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except StorageUploadError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except QueueConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except QueuePublishError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal Server Error",
        ) from exc

    return IngestResponse(
        message="File accepted for ingestion",
        document_id=result.document_id,
        status=result.status,
        filename=result.filename,
        index=result.index,
        size_in_bytes=result.size_in_bytes,
        sha256=result.sha256,
        s3_uri=result.s3_uri,
    )


@router.get(
    "/ingest/{document_id}",
    response_model=IngestResponse,
    status_code=status.HTTP_200_OK,
)
async def get_document_status(
    document_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> IngestResponse:
    try:
        result = await ingest_service.get_document_status(
            db,
            user_id=current_user.id,
            document_id=document_id,
        )
    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal Server Error",
        ) from exc

    return IngestResponse(
        message="Document status retrieved",
        document_id=result.document_id,
        status=result.status,
        filename=result.filename,
        index=result.index,
        size_in_bytes=result.size_in_bytes,
        sha256=result.sha256,
        s3_uri=result.s3_uri,
    )
