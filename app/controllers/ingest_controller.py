"""HTTP controller for the document ingestion endpoint."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.controllers.dependencies import get_current_user
from app.core.exceptions import (
    FileTooLargeError,
    InvalidFileContentError,
    InvalidRequestError,
    StorageConfigurationError,
    StorageUploadError,
    UnsupportedFileTypeError,
)
from app.models.user import User
from app.schemas.ingest import IngestMetadata, IngestResponse
from app.services import ingest_service

router = APIRouter(
    tags=["ingest"],
    max_body_size=ingest_service.MAX_REQUEST_SIZE,
    form_limits={"max_files": 1, "max_fields": 10},
)


@router.post(
    "/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest(
    current_user: Annotated[User, Depends(get_current_user)],
    file: UploadFile = File(...),
    metadata: IngestMetadata = Form(...),
) -> IngestResponse:
    filename = file.filename or ""
    content = await file.read(ingest_service.MAX_FILE_SIZE + 1)
    await file.close()

    try:
        result = await ingest_service.ingest_file(
            filename=filename,
            metadata=metadata,
            content=content,
            user_id=current_user.id,
        )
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
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal Server Error",
        ) from exc

    return IngestResponse(
        message="File accepted for ingestion",
        filename=result.filename,
        index=result.index,
        size_in_bytes=result.size_in_bytes,
        sha256=result.sha256,
        s3_uri=result.s3_uri,
    )
