"""FastAPI request dependencies."""

import inspect
from collections.abc import Generator
from typing import TYPE_CHECKING, Any, Optional

from fastapi import Depends, HTTPException, Request, status
from lectra_core.config import Settings, get_settings

if TYPE_CHECKING:
    from lectra_core.embeddings.base import EmbeddingProvider
    from lectra_core.generation.service import GenerationService
    from lectra_core.retrieval.remote import RemoteRetrievalService
    from lectra_core.retrieval.service import RetrievalService
    from lectra_core.vectorstore.qdrant import QdrantVectorStore
    from sqlalchemy.orm import Session


def get_db_session(
    settings: Settings = Depends(get_settings),
) -> Generator["Session", None, None]:
    """Provide a database session dependency bound to active application settings."""
    from lectra_core.db.session import get_db

    yield from get_db(settings)


def get_optional_db_session(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> Generator[Optional["Session"], None, None]:
    """Yield a SQLite session in DEVELOPER mode, or None in USER mode without opening SQLite."""
    if settings.app_mode == "USER":
        yield None
        return

    override = request.app.dependency_overrides.get(get_db_session)
    if override is not None:
        if inspect.isgeneratorfunction(override):
            yield from override()
        else:
            yield override()
        return

    from lectra_core.db.session import get_db

    yield from get_db(settings)


def require_developer_mode(settings: Settings = Depends(get_settings)) -> None:
    """Guard administrative ingestion and job endpoints against USER-mode access."""
    if settings.app_mode == "USER":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Playlist ingestion is disabled in USER mode. "
                "Administrative endpoints are not available in USER mode."
            ),
        )


def get_qdrant_vector_store(
    settings: Settings = Depends(get_settings),
) -> Generator["QdrantVectorStore", None, None]:
    """Provide a QdrantVectorStore instance and close remote clients after the request."""
    from lectra_core.vectorstore.qdrant import QdrantVectorStore

    store = QdrantVectorStore(settings=settings)
    try:
        yield store
    finally:
        store.close()


def get_embedding_provider(
    settings: Settings = Depends(get_settings),
) -> "EmbeddingProvider":
    """Select hosted embedding client in USER hosted mode, or local EmbeddingService."""
    if settings.app_mode == "USER" and settings.embedding_provider == "hosted":
        from lectra_core.embeddings.hosted import HostedEmbeddingClient

        return HostedEmbeddingClient(settings=settings)

    from lectra_core.embeddings.service import EmbeddingService

    return EmbeddingService(settings=settings)


def get_retrieval_service(
    settings: Settings = Depends(get_settings),
) -> "RetrievalService | RemoteRetrievalService":
    """Provide a retrieval service instance bound to active settings.

    If RETRIEVAL_API_URL is explicitly configured, RemoteRetrievalService is used.
    Otherwise RetrievalService is used with either HostedEmbeddingClient (USER hosted mode)
    or local EmbeddingService (DEVELOPER / local mode).
    """
    if settings.retrieval_api_url:
        from lectra_core.retrieval.remote import RemoteRetrievalService

        return RemoteRetrievalService(settings=settings)
    from lectra_core.retrieval.service import RetrievalService

    embedding_provider = get_embedding_provider(settings=settings)
    return RetrievalService(settings=settings, embedding_service=embedding_provider)


def get_generation_service(
    settings: Settings = Depends(get_settings),
    retrieval_service: Any = Depends(get_retrieval_service),
) -> "GenerationService":
    """Provide a generation service instance bound to active settings."""
    from lectra_core.generation.service import GenerationService

    return GenerationService(settings=settings, retrieval_service=retrieval_service)
