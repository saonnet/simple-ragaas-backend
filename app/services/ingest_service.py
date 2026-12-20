"""Business logic for document ingestion."""

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

from app.core.exceptions import (
    FileTooLargeError,
    InvalidFileContentError,
    InvalidRequestError,
    UnsupportedFileTypeError,
)
from app.schemas.ingest import ChunkingConfiguration, IngestMetadata
from app.services import storage_service

ALLOWED_EXTENSIONS = frozenset({".pdf", ".md", ".txt"})
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB
# Transport-level cap: the file plus multipart headers and text fields. The
# exact file-size limit is enforced separately once the content is read.
MAX_REQUEST_SIZE = MAX_FILE_SIZE + 1024 * 1024
PDF_MAGIC_BYTES = b"%PDF-"


@dataclass(frozen=True)
class IngestResult:
    """Outcome of a successful ingestion request."""

    filename: str
    index: str
    size_in_bytes: int
    sha256: str
    s3_uri: str
    chunking_configuration: ChunkingConfiguration | None = None
    embedding_model: str | None = None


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


async def ingest_file(
    filename: str,
    metadata: IngestMetadata,
    content: bytes,
    *,
    user_id: int,
) -> IngestResult:
    """Validate an uploaded document and upload it to AWS S3.

    Checks the filename, extension, file size, and content format, then
    streams the content to S3 and returns the accepted ingestion data along
    with the content's SHA-256 fingerprint and storage URI.

    Args:
        filename: Name of the uploaded file, used to determine its extension.
        metadata: Validated non-file form fields for the request.
        content: Raw bytes of the uploaded file.
        user_id: Authenticated owner of the uploaded document.

    Returns:
        IngestResult describing the stored document and its ingestion metadata.

    Raises:
        InvalidRequestError: If the filename is blank.
        UnsupportedFileTypeError: If the file extension is not allowed.
        FileTooLargeError: If the file exceeds ``MAX_FILE_SIZE`` bytes.
        InvalidFileContentError: If the content fails format validation.
        StorageConfigurationError: If S3 settings are missing or invalid.
        StorageUploadError: If the upload to S3 fails.
    """
    clean_filename = _validate_filename(filename)
    extension = _validate_extension(clean_filename)

    if len(content) > MAX_FILE_SIZE:
        raise FileTooLargeError(
            f"File size exceeds the {MAX_FILE_SIZE // (1024 * 1024)} MB limit."
        )

    _validate_content(extension, content)

    sha256 = _compute_sha256(content)

    s3_uri = await storage_service.upload_stream(
        user_id=user_id,
        index=metadata.index,
        sha256=sha256,
        extension=extension,
        stream=io.BytesIO(content),
        content_type=storage_service.content_type_for_extension(extension),
    )

    return IngestResult(
        filename=clean_filename,
        index=metadata.index,
        size_in_bytes=len(content),
        sha256=sha256,
        s3_uri=s3_uri,
        chunking_configuration=metadata.chunking_configuration,
        embedding_model=metadata.embedding_model,
    )
