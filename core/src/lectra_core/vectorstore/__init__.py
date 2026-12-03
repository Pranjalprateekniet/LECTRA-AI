"""Vector store package for Revision RAG."""

from typing import TYPE_CHECKING, Any

from lectra_core.vectorstore.qdrant import (
    EXPECTED_VECTOR_SIZE,
    PLAYLISTS_COLLECTION_NAME,
    IncompatibleCollectionError,
    QdrantVectorStore,
)

if TYPE_CHECKING:
    from lectra_core.vectorstore.service import IndexingResult, IndexingService

__all__ = [
    "EXPECTED_VECTOR_SIZE",
    "PLAYLISTS_COLLECTION_NAME",
    "IncompatibleCollectionError",
    "IndexingResult",
    "IndexingService",
    "QdrantVectorStore",
]


def __getattr__(name: str) -> Any:
    if name in ("IndexingResult", "IndexingService"):
        from lectra_core.vectorstore import service

        return getattr(service, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
