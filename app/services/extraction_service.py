"""Extract normalized text from supported document types."""

import io
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader

from app.core.exceptions import DocumentExtractionError

MAX_PDF_PAGES = 500
MAX_EXTRACTED_CHARS = 2_000_000


@dataclass(frozen=True)
class ExtractedPage:
    """Normalized text extracted from one page or a non-paginated document."""

    page_number: int | None
    text: str


@dataclass(frozen=True)
class ExtractedDocument:
    """Pages extracted from one uploaded document."""

    pages: list[ExtractedPage]

    @property
    def page_count(self) -> int:
        """Return the number of extracted pages."""
        return len(self.pages)

    @property
    def char_count(self) -> int:
        """Return the total number of extracted characters."""
        return sum(len(page.text) for page in self.pages)


def _normalize_text(text: str) -> str:
    """Normalize newlines and Unicode, and remove control characters."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(
        ch for ch in text if ch in ("\n", "\t") or unicodedata.category(ch) != "Cc"
    )
    return unicodedata.normalize("NFC", text)


def _extract_pdf(content: bytes) -> ExtractedDocument:
    """Extract normalized text from each PDF page using pypdf."""
    try:
        reader = PdfReader(io.BytesIO(content))
    except Exception as exc:
        raise DocumentExtractionError("Failed to read PDF document.") from exc

    if reader.is_encrypted:
        try:
            decrypted = reader.decrypt("")
        except Exception as exc:
            raise DocumentExtractionError(
                "Encrypted PDF is not supported."
            ) from exc
        if not decrypted:
            raise DocumentExtractionError("Encrypted PDF is not supported.")

    try:
        page_count = len(reader.pages)
    except Exception as exc:
        raise DocumentExtractionError("Failed to read PDF pages.") from exc

    if page_count == 0:
        raise DocumentExtractionError("PDF document has no pages.")
    if page_count > MAX_PDF_PAGES:
        raise DocumentExtractionError(
            f"PDF has too many pages (maximum is {MAX_PDF_PAGES})."
        )

    pages: list[ExtractedPage] = []
    total_chars = 0
    for page_number in range(1, page_count + 1):
        try:
            page = reader.pages[page_number - 1]
            text = page.extract_text() or ""
        except Exception as exc:
            raise DocumentExtractionError(
                f"Failed to extract text from PDF page {page_number}."
            ) from exc

        text = _normalize_text(text)
        total_chars += len(text)
        if total_chars > MAX_EXTRACTED_CHARS:
            raise DocumentExtractionError(
                "Extracted text exceeds the maximum allowed size."
            )
        pages.append(ExtractedPage(page_number=page_number, text=text))

    if not any(page.text.strip() for page in pages):
        raise DocumentExtractionError(
            "No extractable text found in PDF (possibly scanned; OCR is not "
            "supported)."
        )

    return ExtractedDocument(pages=pages)


def _extract_plain_text(content: bytes) -> ExtractedDocument:
    """Decode and normalize UTF-8 markdown or plain text."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DocumentExtractionError(
            "File content must be valid UTF-8."
        ) from exc

    text = _normalize_text(text)
    if len(text) > MAX_EXTRACTED_CHARS:
        raise DocumentExtractionError(
            "Extracted text exceeds the maximum allowed size."
        )
    if not text.strip():
        raise DocumentExtractionError("Document contains no extractable text.")

    return ExtractedDocument(
        pages=[ExtractedPage(page_number=None, text=text)]
    )


def extract_document(content: bytes, *, filename: str) -> ExtractedDocument:
    """Extract normalized text based on the document's file extension.

    Raises:
        DocumentExtractionError: If the file cannot be parsed or has no text.
    """
    extension = Path(filename).suffix.lower()
    if extension == ".pdf":
        return _extract_pdf(content)
    if extension in (".md", ".txt"):
        return _extract_plain_text(content)
    raise DocumentExtractionError(
        "Unsupported file type for text extraction."
    )
