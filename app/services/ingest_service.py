"""Business logic for document ingestion."""

import hashlib
import io
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    DocumentAlreadyExistsError,
    DocumentLimitExceededError,
    FileTooLargeError,
    InvalidFileContentError,
    InvalidRequestError,
    UnsupportedFileTypeError,
)
from app.schemas.ingest import ChunkingConfiguration, IngestMetadata
from app.services import (
    document_service,
    index_service,
    queue_service,
    storage_service,
)

ALLOWED_EXTENSIONS = frozenset({".pdf", ".md", ".txt"})
MAX_FILE_SIZE = 5 * 1024 * 1024  # 5 MB
# Transport-level cap: the file plus multipart headers and text fields. The
# exact file-size limit is enforced separately once the content is read.
MAX_REQUEST_SIZE = MAX_FILE_SIZE + 1024 * 1024
PDF_MAGIC_BYTES = b"%PDF-"


@dataclass(frozen=True)
class IngestResult:
    """Outcome of a successful ingestion request."""

    document_id: uuid.UUID
    status: str
    filename: str
    index: str
    size_in_bytes: int
    sha256: str
    s3_uri: str
    chunking_configuration: ChunkingConfiguration | None = None


@dataclass(frozen=True)
class DocumentStatusResult:
    """Current state of a persisted document."""

    document_id: uuid.UUID
    status: str
    filename: str
    index: str
    size_in_bytes: int
    sha256: str
    s3_uri: str


def _validate_filename(filename: str) -> str:
    """Return the trimmed filename, rejecting names that are blank.

    Raises:
        InvalidRequestError: If the filename is empty after stripping.
    """
    name = filename.strip()
    if not name:
        raise InvalidRequestError("File name is required.")
    return name


def _validate_extension(filename: str) -> str:
    """Return the lowercased extension if it is an allowed document type.

    Raises:
        UnsupportedFileTypeError: If the extension is not .pdf, .md, or .txt.
    """
    extension = Path(filename).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise UnsupportedFileTypeError(
            "Unsupported file type. Only .pdf, .md, and .txt files are allowed."
        )
    return extension


def _validate_content(extension: str, content: bytes) -> None:
    """Validate the uploaded bytes against their file extension.

    PDFs must start with the ``%PDF-`` magic bytes; markdown and text files
    must decode as strict UTF-8.

    Raises:
        InvalidFileContentError: If the content does not match its extension.
    """
    if extension == ".pdf":
        if not content.startswith(PDF_MAGIC_BYTES):
            raise InvalidFileContentError(
                "Invalid PDF file: magic bytes do not match %PDF-."
            )
        return

    try:
        content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidFileContentError(
            "File content must be valid UTF-8."
        ) from exc


def _compute_sha256(content: bytes) -> str:
    """Return the hex-encoded SHA-256 digest of the file content."""
    return hashlib.sha256(content).hexdigest()


def resolve_chunking_configuration(
    config: ChunkingConfiguration | None,
) -> ChunkingConfiguration:
    """Return an effective chunking configuration with defaults applied."""
    if config is None:
        return ChunkingConfiguration(
            chunking_strategy=settings.default_chunking_strategy,
            chunk_overlap=settings.default_chunk_overlap,
            chunk_size=settings.default_chunk_size,
        )

    return ChunkingConfiguration(
        chunking_strategy=(
            config.chunking_strategy
            if config.chunking_strategy is not None
            else settings.default_chunking_strategy
        ),
        chunk_overlap=(
            config.chunk_overlap
            if config.chunk_overlap is not None
            else settings.default_chunk_overlap
        ),
        chunk_size=(
            config.chunk_size
            if config.chunk_size is not None
            else settings.default_chunk_size
        ),
        recursive_chunking_delimiters=config.recursive_chunking_delimiters,
    )


async def ingest_file(
    db: AsyncSession,
    filename: str,
    metadata: IngestMetadata,
    content: bytes,
    *,
    user_id: int,
) -> IngestResult:
    """Validate an uploaded document and upload it to AWS S3.

    Checks that the target index exists for the authenticated user, then
    validates the filename, extension, file size, and content format before
    streaming the content to S3.

    Args:
        db: Database session used to resolve the target index.
        filename: Name of the uploaded file, used to determine its extension.
        metadata: Validated non-file form fields for the request.
        content: Raw bytes of the uploaded file.
        user_id: Authenticated owner of the uploaded document.

    Returns:
        IngestResult describing the stored document and its ingestion metadata.

    Raises:
        IndexNotFoundError: If the index does not exist for this user.
        DocumentLimitExceededError: If the index already has the maximum
            number of documents.
        DocumentAlreadyExistsError: If the index already has a document with
            the same content hash.
        InvalidRequestError: If the filename is blank.
        UnsupportedFileTypeError: If the file extension is not allowed.
        FileTooLargeError: If the file exceeds ``MAX_FILE_SIZE`` bytes.
        InvalidFileContentError: If the content fails format validation.
        StorageConfigurationError: If S3 settings are missing or invalid.
        StorageUploadError: If the upload to S3 fails.
        QueueConfigurationError: If SQS settings are missing or invalid.
        QueuePublishError: If enqueueing the ingestion job fails.
    """
    index = await index_service.get_index(
        db,
        user_id=user_id,
        index_name=metadata.index,
    )
    index_id = index.id
    index_name = index.name

    clean_filename = _validate_filename(filename)
    extension = _validate_extension(clean_filename)

    if len(content) > MAX_FILE_SIZE:
        raise FileTooLargeError(
            f"File size exceeds the {MAX_FILE_SIZE // (1024 * 1024)} MB limit."
        )

    _validate_content(extension, content)

    sha256 = _compute_sha256(content)
    chunking_configuration = resolve_chunking_configuration(
        metadata.chunking_configuration
    )

    max_documents = settings.max_documents_per_index
    if index.document_count >= max_documents:
        raise DocumentLimitExceededError(
            f"Index already has the maximum of {max_documents} documents."
        )

    if await document_service.document_exists(
        db,
        index_id=index_id,
        sha256=sha256,
    ):
        raise DocumentAlreadyExistsError(
            "Document with identical content already exists in this index."
        )

    content_type = storage_service.content_type_for_extension(extension)
    s3_uri = await storage_service.upload_stream(
        user_id=user_id,
        index=index_name,
        sha256=sha256,
        extension=extension,
        stream=io.BytesIO(content),
        content_type=content_type,
    )

    try:
        document = await document_service.create_queued_document(
            db,
            index_id=index_id,
            user_id=user_id,
            filename=clean_filename,
            content_type=content_type,
            size_bytes=len(content),
            s3_uri=s3_uri,
            sha256=sha256,
            chunking_configuration=chunking_configuration.model_dump(),
            max_documents=max_documents,
        )
    except Exception as exc:
        if not isinstance(exc, DocumentAlreadyExistsError):
            try:
                await storage_service.delete_object(
                    user_id=user_id,
                    index=index_name,
                    sha256=sha256,
                    extension=extension,
                )
            except Exception:
                pass
        raise

    await queue_service.enqueue_document(document.id)

    return IngestResult(
        document_id=document.id,
        status=document.status,
        filename=clean_filename,
        index=index_name,
        size_in_bytes=len(content),
        sha256=sha256,
        s3_uri=s3_uri,
        chunking_configuration=chunking_configuration,
    )


async def get_document_status(
    db: AsyncSession,
    *,
    user_id: int,
    document_id: uuid.UUID,
) -> DocumentStatusResult:
    """Return the current status of a document owned by the user.

    Raises:
        DocumentNotFoundError: If the document does not exist for this user.
    """
    record = await document_service.get_document_for_user(
        db,
        user_id=user_id,
        document_id=document_id,
    )
    document = record.document
    return DocumentStatusResult(
        document_id=document.id,
        status=document.status,
        filename=document.filename,
        index=record.index_name,
        size_in_bytes=document.size_bytes,
        sha256=document.sha256,
        s3_uri=document.s3_uri,
    )
