"""Retrieval module: semantic similarity search for YouTube revision chunks."""

from typing import TYPE_CHECKING, Any

from lectra_core.retrieval.exceptions import RetrievalError
from lectra_core.retrieval.filters import build_qdrant_filter
from lectra_core.retrieval.schemas import (
    RetrievalFilter,
    RetrievalQuery,
    SearchResponse,
    SearchResultItem,
)

if TYPE_CHECKING:
    from lectra_core.retrieval.service import RetrievalService

__all__ = [
    "RetrievalError",
    "RetrievalFilter",
    "RetrievalQuery",
    "RetrievalService",
    "SearchResponse",
    "SearchResultItem",
    "build_qdrant_filter",
]


def __getattr__(name: str) -> Any:
    if name == "RetrievalService":
        from lectra_core.retrieval.service import RetrievalService

        return RetrievalService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
