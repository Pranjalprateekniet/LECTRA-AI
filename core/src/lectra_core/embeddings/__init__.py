"""Embeddings package for Revision RAG."""

from typing import TYPE_CHECKING, Any

from lectra_core.embeddings.base import (
    DOCUMENT_PROMPT_TEMPLATE,
    EXPECTED_EMBEDDING_DIM,
    QUERY_PROMPT_TEMPLATE,
    EmbeddingError,
    EmbeddingProvider,
    format_document_text,
    format_query_text,
)

if TYPE_CHECKING:
    from lectra_core.embeddings.hosted import HostedEmbeddingClient
    from lectra_core.embeddings.model import EmbeddingModelManager, resolve_embedding_device
    from lectra_core.embeddings.service import EmbeddingService

__all__ = [
    "DOCUMENT_PROMPT_TEMPLATE",
    "EXPECTED_EMBEDDING_DIM",
    "EmbeddingError",
    "EmbeddingModelManager",
    "EmbeddingProvider",
    "EmbeddingService",
    "HostedEmbeddingClient",
    "QUERY_PROMPT_TEMPLATE",
    "format_document_text",
    "format_query_text",
    "resolve_embedding_device",
]


def __getattr__(name: str) -> Any:
    if name in ("EmbeddingModelManager", "resolve_embedding_device"):
        from lectra_core.embeddings import model

        return getattr(model, name)
    if name == "EmbeddingService":
        from lectra_core.embeddings.service import EmbeddingService

        return EmbeddingService
    if name == "HostedEmbeddingClient":
        from lectra_core.embeddings.hosted import HostedEmbeddingClient

        return HostedEmbeddingClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
