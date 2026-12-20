"""Split extracted document text into chunks using chonkie.

Chunk sizes and overlaps are measured in **characters**. Chonkie is configured
with its character tokenizer so ``chunk_size`` and ``chunk_overlap`` map
directly to the values stored in ``documents.chunking_configuration``.

PDFs are chunked per page so each chunk can carry its 1-based page number for
citations. Markdown and plain text documents are chunked as a single page with
``page_number=None``.
"""

from dataclasses import dataclass
from typing import Any

import numpy as np
from chonkie import (
    BaseEmbeddings,
    CharacterTokenizer,
    OverlapRefinery,
    RecursiveChunker,
    RecursiveLevel,
    RecursiveRules,
    SemanticChunker,
    TokenChunker,
)

from app.core.config import VALID_CHUNKING_STRATEGIES
from app.core.exceptions import DocumentChunkingError
from app.schemas.ingest import ChunkingConfiguration
from app.services import embedding_service
from app.services.extraction_service import ExtractedDocument

# Sentence delimiters used by the semantic chunker.
SEMANTIC_DELIMITERS = [". ", "! ", "? ", "\n"]


@dataclass(frozen=True)
class DocumentChunk:
    """One chunk of extracted document text."""

    chunk_index: int
    page_number: int | None
    text: str
    char_count: int
    start_index: int
    end_index: int


@dataclass(frozen=True)
class ChunkingResult:
    """Chunks produced from one document and the config used to make them."""

    chunks: list[DocumentChunk]
    strategy: str
    chunk_size: int
    chunk_overlap: int


class _BedrockEmbeddings(BaseEmbeddings):
    """Chonkie embedding adapter backed by the index's Bedrock model."""

    def __init__(self, *, model: str, dimensions: int) -> None:
        super().__init__()
        self._model = model
        self._dimensions = dimensions
        self._tokenizer = CharacterTokenizer()

    def embed(self, text: str) -> np.ndarray:
        """Embed one text string as a float32 vector."""
        vector = embedding_service.embed_texts_sync(
            [text],
            model=self._model,
            dimensions=self._dimensions,
        )[0]
        return np.asarray(vector, dtype=np.float32)

    def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        """Embed several texts in as few provider calls as possible."""
        vectors = embedding_service.embed_texts_sync(
            texts,
            model=self._model,
            dimensions=self._dimensions,
        )
        return [np.asarray(vector, dtype=np.float32) for vector in vectors]

    @property
    def dimension(self) -> int:
        """Return the configured embedding dimensions."""
        return self._dimensions

    def get_tokenizer(self) -> Any:
        """Return a character tokenizer so chunk sizes are characters."""
        return self._tokenizer


def _validate_configuration(config: ChunkingConfiguration) -> None:
    """Ensure the chunking configuration can be applied safely."""
    if config.chunking_strategy not in VALID_CHUNKING_STRATEGIES:
        valid = ", ".join(sorted(VALID_CHUNKING_STRATEGIES))
        raise DocumentChunkingError(
            f"Invalid chunking strategy; expected one of: {valid}."
        )
    if config.chunk_size is None or config.chunk_size <= 0:
        raise DocumentChunkingError(
            "chunk_size must be greater than 0 to split a document."
        )
    if config.chunk_overlap is None or config.chunk_overlap < 0:
        raise DocumentChunkingError(
            "chunk_overlap must be 0 or greater to split a document."
        )
    if config.chunk_overlap >= config.chunk_size:
        raise DocumentChunkingError(
            "chunk_overlap must be less than chunk_size."
        )


def _recursive_rules(delimiters: list[str] | None) -> RecursiveRules:
    """Build recursive rules, honoring configured delimiters when present."""
    if not delimiters:
        return RecursiveRules()
    return RecursiveRules(
        levels=[
            RecursiveLevel(delimiters=list(delimiters), include_delim="prev"),
            RecursiveLevel(whitespace=True, include_delim="prev"),
            RecursiveLevel(whitespace=False, include_delim="prev"),
        ]
    )


def _build_chunker(
    config: ChunkingConfiguration,
    embeddings: BaseEmbeddings | None,
):
    """Create the chonkie chunker for the configured strategy.

    Overlap is applied uniformly by :class:`OverlapRefinery` afterwards, so
    each chunker splits without its own overlap handling.
    """
    assert config.chunk_size is not None
    strategy = config.chunking_strategy
    if strategy == "fixed":
        return TokenChunker(
            tokenizer="character",
            chunk_size=config.chunk_size,
            chunk_overlap=0,
        )
    if strategy == "recursive":
        return RecursiveChunker(
            tokenizer="character",
            chunk_size=config.chunk_size,
            rules=_recursive_rules(config.recursive_chunking_delimiters),
        )
    if strategy == "semantic":
        if embeddings is None:
            raise DocumentChunkingError(
                "Semantic chunking requires the index embedding model."
            )
        return SemanticChunker(
            embedding_model=embeddings,
            chunk_size=config.chunk_size,
            delim=SEMANTIC_DELIMITERS,
        )
    raise DocumentChunkingError(f"Unsupported chunking strategy: {strategy}.")


def _chunk_page(
    text: str,
    *,
    page_number: int | None,
    chunker: Any,
    refinery: OverlapRefinery | None,
    next_index: int,
) -> list[DocumentChunk]:
    """Split one page's text and attach character offsets and indices."""
    raw_chunks = chunker.chunk(text)
    if refinery is not None and len(raw_chunks) > 1:
        raw_chunks = refinery.refine(raw_chunks)

    chunks: list[DocumentChunk] = []
    search_from = 0
    for raw_chunk in raw_chunks:
        chunk_text = raw_chunk.text
        if not chunk_text.strip():
            continue

        # Refineries add overlap context without updating offsets, so locate
        # the (contiguous) chunk text in the page to recover true offsets.
        start = text.find(chunk_text, search_from)
        if start < 0:
            start = text.find(chunk_text)
        if start < 0:
            start = search_from
        end = min(start + len(chunk_text), len(text))
        search_from = start + 1

        chunks.append(
            DocumentChunk(
                chunk_index=next_index + len(chunks),
                page_number=page_number,
                text=chunk_text,
                char_count=len(chunk_text),
                start_index=start,
                end_index=end,
            )
        )
    return chunks


def chunk_document(
    extracted: ExtractedDocument,
    config: ChunkingConfiguration,
    *,
    embedding_model: str | None = None,
    embedding_dimensions: int | None = None,
) -> ChunkingResult:
    """Split an extracted document using its resolved chunking configuration.

    Args:
        extracted: Pages produced by the extraction service.
        config: Resolved chunking configuration stored on the document.
        embedding_model: Index embedding model, required for semantic chunking.
        embedding_dimensions: Index embedding dimensions, required for semantic
            chunking.

    Raises:
        DocumentChunkingError: If the configuration is invalid or the document
            cannot be split.
    """
    _validate_configuration(config)
    assert config.chunking_strategy is not None
    assert config.chunk_size is not None
    assert config.chunk_overlap is not None

    embeddings: BaseEmbeddings | None = None
    if config.chunking_strategy == "semantic":
        if not embedding_model or not embedding_dimensions:
            raise DocumentChunkingError(
                "Semantic chunking requires the index embedding model and "
                "dimensions."
            )
        embeddings = _BedrockEmbeddings(
            model=embedding_model,
            dimensions=embedding_dimensions,
        )

    chunker = _build_chunker(config, embeddings)
    refinery = (
        OverlapRefinery(
            tokenizer="character",
            context_size=config.chunk_overlap,
            method="suffix",
        )
        if config.chunk_overlap > 0
        else None
    )

    all_chunks: list[DocumentChunk] = []
    for page in extracted.pages:
        if not page.text.strip():
            continue
        all_chunks.extend(
            _chunk_page(
                page.text,
                page_number=page.page_number,
                chunker=chunker,
                refinery=refinery,
                next_index=len(all_chunks),
            )
        )

    return ChunkingResult(
        chunks=all_chunks,
        strategy=config.chunking_strategy,
        chunk_size=config.chunk_size,
        chunk_overlap=config.chunk_overlap,
    )
