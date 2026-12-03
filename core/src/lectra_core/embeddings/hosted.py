"""HTTPX-based client for hosted EmbeddingGemma 2 query inference.

Canonical JSON contract:
  Request:  POST <EMBEDDING_API_URL>
            Authorization: Bearer <EMBEDDING_API_KEY>
            {"inputs": "task: search result | query: <cleaned_query>"}
  Response: 200 OK
            {"embedding": [<768 finite float32 values with L2 norm ~ 1.0>]}

Also accepts {"embeddings": [[...]]} or a bare vector/nested vector list.
"""

import math
from typing import Any, List, Optional
from urllib.parse import urlparse

import httpx

from lectra_core.config import Settings, get_settings
from lectra_core.embeddings.base import (
    EXPECTED_EMBEDDING_DIM,
    EmbeddingError,
    format_query_text,
)
from lectra_core.logging import get_logger

logger = get_logger("lectra.embeddings.hosted")

NORM_TOLERANCE = 1e-3


def _safe_endpoint_label(url: str) -> str:
    """Return scheme + host only so paths/tokens in URLs are never logged."""
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else "<configured>"


def _extract_vector(payload: Any) -> List[float]:
    """Extract and validate a 768-dimensional L2-normalized float vector from response JSON."""
    raw_vec: Any = None
    if isinstance(payload, dict):
        if "embedding" in payload:
            raw_vec = payload["embedding"]
        elif "embeddings" in payload and isinstance(payload["embeddings"], list):
            embs = payload["embeddings"]
            if len(embs) == 1:
                raw_vec = embs[0]
    elif isinstance(payload, list):
        if payload and isinstance(payload[0], list):
            if len(payload) == 1:
                raw_vec = payload[0]
        else:
            raw_vec = payload

    if not isinstance(raw_vec, list):
        raise EmbeddingError("Hosted embedding response did not contain a valid embedding vector.")

    if len(raw_vec) != EXPECTED_EMBEDDING_DIM:
        raise EmbeddingError(
            f"Expected {EXPECTED_EMBEDDING_DIM}-dimensional embedding, got {len(raw_vec)}."
        )

    vector: List[float] = []
    sq_sum = 0.0
    for idx, val in enumerate(raw_vec):
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise EmbeddingError(f"Non-numeric value at embedding index {idx}.")
        fval = float(val)
        if not math.isfinite(fval):
            raise EmbeddingError(f"Non-finite value ({fval}) at embedding index {idx}.")
        vector.append(fval)
        sq_sum += fval * fval

    norm = math.sqrt(sq_sum)
    if abs(norm - 1.0) > NORM_TOLERANCE:
        raise EmbeddingError(
            f"Hosted embedding vector is not L2-normalized (norm={norm:.6f}, expected ~1.0)."
        )

    return vector


class HostedEmbeddingClient:
    """Stateless HTTPX client for generating 768d EmbeddingGemma 2 query vectors remotely."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        client: Optional[httpx.Client] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._custom_client = client
        self._owned_client: Optional[httpx.Client] = None

    def _validate_config(self) -> tuple[str, str]:
        url = self.settings.embedding_api_url
        api_key = self.settings.embedding_api_key
        if not url or not api_key:
            raise EmbeddingError(
                "Hosted embedding requires both EMBEDDING_API_URL and EMBEDDING_API_KEY."
            )
        return url, api_key

    def _get_client(self) -> httpx.Client:
        if self._custom_client is not None:
            return self._custom_client
        if self._owned_client is None:
            self._owned_client = httpx.Client(
                timeout=self.settings.embedding_api_timeout_seconds
            )
        return self._owned_client

    def embed_query(self, query: str) -> List[float]:
        """Format query with official prefix and request a 768d normalized vector."""
        if not query or not query.strip():
            raise ValueError("Query string must not be empty.")

        url, api_key = self._validate_config()
        formatted_query = format_query_text(query)
        endpoint_label = _safe_endpoint_label(url)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        body = {"inputs": formatted_query}

        try:
            response = self._get_client().post(url, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            logger.error(
                "Hosted embedding request timed out",
                extra={"endpoint": endpoint_label, "error": str(exc)},
            )
            raise EmbeddingError("Hosted embedding request timed out.") from exc
        except httpx.RequestError as exc:
            logger.error(
                "Hosted embedding connection failed",
                extra={"endpoint": endpoint_label, "error": str(exc)},
            )
            raise EmbeddingError("Could not connect to hosted embedding endpoint.") from exc

        if response.status_code >= 400:
            logger.error(
                "Hosted embedding endpoint returned error status",
                extra={"endpoint": endpoint_label, "status_code": response.status_code},
            )
            raise EmbeddingError(
                f"Hosted embedding endpoint returned HTTP {response.status_code}."
            )

        try:
            payload = response.json()
        except Exception as exc:
            raise EmbeddingError("Hosted embedding endpoint returned invalid JSON.") from exc

        return _extract_vector(payload)

    def check_health(self) -> tuple[bool, Optional[str]]:
        """Check hosted embedding endpoint readiness via GET /health if supported."""
        try:
            url, api_key = self._validate_config()
        except EmbeddingError as exc:
            return False, str(exc)

        parsed = urlparse(url)
        health_url = f"{parsed.scheme}://{parsed.netloc}/health"
        headers = {"Authorization": f"Bearer {api_key}"}

        try:
            timeout = min(self.settings.embedding_api_timeout_seconds, 5.0)
            if self._custom_client is not None:
                resp = self._custom_client.get(health_url, headers=headers)
            else:
                resp = httpx.get(health_url, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                return True, None
            return False, f"HTTP {resp.status_code}"
        except Exception as exc:
            return False, str(exc)

    def close(self) -> None:
        """Close owned HTTPX client if instantiated."""
        if self._owned_client is not None:
            try:
                self._owned_client.close()
            except Exception:
                pass
            self._owned_client = None
