"""Health check API endpoints."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
from fastapi import APIRouter, Depends, Response, status
from lectra_backend.dependencies import get_optional_db_session
from lectra_core.config import Settings, get_settings
from sqlalchemy import select
from sqlalchemy.orm import Session

router = APIRouter(tags=["health"])


def _resolve_retrieval_health_url(retrieval_api_url: str) -> str:
    """Derive the hosted retrieval service /health URL from RETRIEVAL_API_URL."""
    clean_base = retrieval_api_url.rstrip("/")
    for suffix in ("/api/v1/retrieve", "/retrieve", "/api/v1"):
        if clean_base.endswith(suffix):
            clean_base = clean_base[: -len(suffix)]
            break
    return f"{clean_base}/health"


def _check_qdrant_connectivity(settings: Settings) -> tuple[bool, Optional[str], bool]:
    """Verify Qdrant connectivity and return (healthy, error_message, is_local)."""
    from lectra_core.vectorstore.qdrant import QdrantVectorStore

    try:
        with QdrantVectorStore(settings=settings) as vs:
            is_local = vs.is_local
            if is_local and not Path(settings.qdrant_path).exists():
                return False, f"Local Qdrant path not found: {settings.qdrant_path}", True
            vs.client.get_collections()
            return True, None, is_local
    except Exception as exc:
        is_local = not bool(settings.qdrant_url and settings.qdrant_api_key)
        return False, str(exc), is_local


def _check_remote_retrieval_health(settings: Settings) -> tuple[bool, Optional[str]]:
    """Verify hosted retrieval service health when RETRIEVAL_API_URL is configured."""
    if not settings.retrieval_api_url:
        return False, "RETRIEVAL_API_URL is not configured"
    health_url = _resolve_retrieval_health_url(settings.retrieval_api_url)
    try:
        timeout = min(settings.retrieval_api_timeout_seconds, 5.0)
        resp = httpx.get(health_url, timeout=timeout)
        if resp.status_code == status.HTTP_200_OK:
            return True, None
        return False, f"HTTP {resp.status_code}"
    except Exception as exc:
        return False, str(exc)


@router.get("/health")
def get_health(
    response: Response,
    settings: Settings = Depends(get_settings),
    db: Optional[Session] = Depends(get_optional_db_session),
) -> Dict[str, Any]:
    """Check application, database (DEVELOPER mode), and Qdrant/retrieval readiness."""
    http_status = status.HTTP_200_OK
    components: Dict[str, Any] = {"api": "healthy"}

    if settings.app_mode == "USER":
        db_status = "not_used"
        components["database"] = db_status

        has_cloud_qdrant = bool(settings.qdrant_url and settings.qdrant_api_key)
        has_remote_retrieval = bool(settings.retrieval_api_url)

        if has_cloud_qdrant:
            qdrant_ok, qdrant_err, _ = _check_qdrant_connectivity(settings)
            components["qdrant_configured"] = qdrant_ok
            components["qdrant_mode"] = "cloud"
            components["qdrant"] = "connected" if qdrant_ok else f"error: {qdrant_err}"
            if not qdrant_ok:
                http_status = status.HTTP_503_SERVICE_UNAVAILABLE
            if has_remote_retrieval:
                components["retrieval_api_configured"] = True
        elif has_remote_retrieval:
            remote_ok, remote_err = _check_remote_retrieval_health(settings)
            components["qdrant_configured"] = remote_ok
            components["qdrant_mode"] = "remote"
            components["retrieval_api_configured"] = True
            components["retrieval_api"] = "connected" if remote_ok else f"error: {remote_err}"
            if not remote_ok:
                http_status = status.HTTP_503_SERVICE_UNAVAILABLE
        else:
            qdrant_ok, qdrant_err, _ = _check_qdrant_connectivity(settings)
            components["qdrant_configured"] = qdrant_ok
            components["qdrant_mode"] = "local"
            components["local_qdrant_path"] = str(settings.qdrant_path)
            components["qdrant"] = "connected" if qdrant_ok else f"error: {qdrant_err}"
            if not qdrant_ok:
                http_status = status.HTTP_503_SERVICE_UNAVAILABLE

        components["embedding_provider"] = settings.embedding_provider
        if settings.embedding_provider == "hosted":
            from lectra_core.embeddings.hosted import HostedEmbeddingClient

            emb_client = HostedEmbeddingClient(settings=settings)
            try:
                emb_ok, emb_err = emb_client.check_health()
            finally:
                emb_client.close()
            components["embedding_configured"] = emb_ok
            components["embedding"] = "connected" if emb_ok else f"error: {emb_err}"
            if not emb_ok:
                http_status = status.HTTP_503_SERVICE_UNAVAILABLE
        else:
            components["embedding_configured"] = True
            components["embedding"] = "local"
    else:
        db_status = "connected"
        try:
            assert db is not None
            db.execute(select(1))
        except Exception as e:
            db_status = f"error: {str(e)}"
            http_status = status.HTTP_503_SERVICE_UNAVAILABLE

        components["database"] = db_status
        components["qdrant_configured"] = bool(settings.qdrant_url) or Path(
            settings.qdrant_path
        ).exists()
        components["qdrant_mode"] = "cloud" if settings.qdrant_url else "local"

    response_payload = {
        "status": "ok" if http_status == status.HTTP_200_OK else "degraded",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "version": "0.1.0",
        "app_mode": settings.app_mode,
        "environment": settings.environment,
        "database": db_status,
        "execution_device": settings.execution_device,
        "components": components,
    }

    if http_status != status.HTTP_200_OK:
        response.status_code = http_status
    return response_payload
