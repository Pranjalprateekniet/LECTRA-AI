"""Shared embedding constants, formatting helpers, protocol, and exceptions.

Zero heavy ML dependencies (no torch/transformers imports).
"""

from typing import List, Optional, Protocol, runtime_checkable

DOCUMENT_PROMPT_TEMPLATE = "title: {title} | text: {text}"
QUERY_PROMPT_TEMPLATE = "task: search result | query: {query}"
EXPECTED_EMBEDDING_DIM = 768


class EmbeddingError(Exception):
    """Raised when embedding generation or validation fails."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Minimal interface for query embedding providers (local or hosted)."""

    def embed_query(self, query: str) -> List[float]:
        """Generate a normalized 768-dimensional embedding vector for a query."""
        ...

    def close(self) -> None:
        """Release any underlying resources."""
        ...


def format_document_text(title: Optional[str], text: str) -> str:
    """Format document text with the official EmbeddingGemma 2 document prefix."""
    clean_title = title.strip() if title and title.strip() else "none"
    return DOCUMENT_PROMPT_TEMPLATE.format(title=clean_title, text=text.strip())


def format_query_text(query: str) -> str:
    """Format search query with the official EmbeddingGemma 2 query task prefix."""
    return QUERY_PROMPT_TEMPLATE.format(query=query.strip())
