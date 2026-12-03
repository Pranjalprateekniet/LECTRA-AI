"""Tests for HostedEmbeddingClient, RetrievalService provider injection, and import isolation."""

import json
import math
import subprocess
import sys
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from lectra_backend.dependencies import get_embedding_provider
from lectra_backend.main import create_app
from lectra_core.config import Settings
from lectra_core.embeddings.base import EXPECTED_EMBEDDING_DIM, EmbeddingError
from lectra_core.embeddings.hosted import HostedEmbeddingClient
from lectra_core.retrieval.exceptions import RetrievalError
from lectra_core.retrieval.service import RetrievalService


def _unit_vector(dim: int = EXPECTED_EMBEDDING_DIM) -> list[float]:
    val = 1.0 / math.sqrt(dim)
    return [val] * dim


def _hosted_settings(**overrides) -> Settings:
    defaults = {
        "app_mode": "USER",
        "environment": "production",
        "embedding_provider": "hosted",
        "embedding_api_url": "https://embed.example.com/embed",
        "embedding_api_key": "hf_secret_token_123",
        "embedding_api_timeout_seconds": 10.0,
        "qdrant_url": "https://example-cluster.qdrant.io",
        "qdrant_api_key": "qdrant-secret",
    }
    defaults.update(overrides)
    return Settings(**defaults)


# --------------------------------------------------------------------------
# 1. Configuration Validation Tests
# --------------------------------------------------------------------------


def test_hosted_embedding_config_requires_url_and_api_key():
    """EMBEDDING_PROVIDER='hosted' requires both EMBEDDING_API_URL and EMBEDDING_API_KEY."""
    with pytest.raises(ValueError, match="EMBEDDING_API_URL and EMBEDDING_API_KEY"):
        Settings(
            app_mode="USER",
            embedding_provider="hosted",
            embedding_api_url=None,
            embedding_api_key="token",
        )

    with pytest.raises(ValueError, match="EMBEDDING_API_URL and EMBEDDING_API_KEY"):
        Settings(
            app_mode="USER",
            embedding_provider="hosted",
            embedding_api_url="https://embed.example.com",
            embedding_api_key=None,
        )


# --------------------------------------------------------------------------
# 2. HostedEmbeddingClient Tests
# --------------------------------------------------------------------------


def test_hosted_client_sends_prefixed_query_with_bearer_auth():
    """Verify exact query prefix, payload, Bearer auth, and valid 768d vector output."""
    expected_vec = _unit_vector()
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"embedding": expected_vec})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = HostedEmbeddingClient(settings=_hosted_settings(), client=http_client)

    vec = client.embed_query("  What is binary search?  ")

    assert captured["method"] == "POST"
    assert captured["url"] == "https://embed.example.com/embed"
    assert captured["auth"] == "Bearer hf_secret_token_123"
    assert captured["body"] == {"inputs": "task: search result | query: What is binary search?"}
    assert len(vec) == EXPECTED_EMBEDDING_DIM
    assert all(isinstance(v, float) for v in vec)


def test_hosted_client_rejects_invalid_dimensions():
    """Invalid vector dimension raises EmbeddingError."""
    http_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"embedding": [0.1] * 384})
        )
    )
    client = HostedEmbeddingClient(settings=_hosted_settings(), client=http_client)

    with pytest.raises(EmbeddingError, match="Expected 768-dimensional embedding, got 384"):
        client.embed_query("test query")


def test_hosted_client_rejects_non_finite_values():
    """Non-finite values (e.g. NaN/Inf) raise EmbeddingError."""
    bad_vec = _unit_vector()
    bad_vec[0] = float("nan")
    # Build raw JSON with NaN-like or stringified non-finite? JSON standard disallows NaN,
    # so test via mocked response object returning non-finite float in python list.
    mock_http = MagicMock()
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"embedding": bad_vec}
    mock_http.post.return_value = mock_resp

    client = HostedEmbeddingClient(settings=_hosted_settings(), client=mock_http)
    with pytest.raises(EmbeddingError, match="Non-finite value"):
        client.embed_query("test query")


def test_hosted_client_rejects_unnormalized_vector():
    """Unnormalized vector (norm != 1.0) raises EmbeddingError."""
    unnormalized = [1.0] * EXPECTED_EMBEDDING_DIM
    http_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"embedding": unnormalized})
        )
    )
    client = HostedEmbeddingClient(settings=_hosted_settings(), client=http_client)

    with pytest.raises(EmbeddingError, match="not L2-normalized"):
        client.embed_query("test query")


@pytest.mark.parametrize("status_code", [401, 403, 429, 500, 503])
def test_hosted_client_handles_http_4xx_and_5xx(status_code):
    """HTTP 4xx and 5xx responses raise EmbeddingError."""
    http_client = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(status_code, text="error"))
    )
    client = HostedEmbeddingClient(settings=_hosted_settings(), client=http_client)

    with pytest.raises(EmbeddingError, match=f"HTTP {status_code}"):
        client.embed_query("test query")


def test_hosted_client_handles_connection_failure():
    """Connection errors raise EmbeddingError."""

    def raise_connect(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=req)

    http_client = httpx.Client(transport=httpx.MockTransport(raise_connect))
    client = HostedEmbeddingClient(settings=_hosted_settings(), client=http_client)

    with pytest.raises(EmbeddingError, match="Could not connect"):
        client.embed_query("test query")


def test_hosted_client_handles_timeout():
    """Timeouts raise EmbeddingError."""

    def raise_timeout(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out", request=req)

    http_client = httpx.Client(transport=httpx.MockTransport(raise_timeout))
    client = HostedEmbeddingClient(settings=_hosted_settings(), client=http_client)

    with pytest.raises(EmbeddingError, match="timed out"):
        client.embed_query("test query")


def test_hosted_client_missing_configuration_raises():
    """Calling embed_query without URL or API key raises EmbeddingError."""
    local_settings = Settings(app_mode="USER", embedding_provider="local")
    client = HostedEmbeddingClient(settings=local_settings)

    with pytest.raises(EmbeddingError, match="EMBEDDING_API_URL and EMBEDDING_API_KEY"):
        client.embed_query("test query")


# --------------------------------------------------------------------------
# 3. RetrievalService Integration Tests
# --------------------------------------------------------------------------


def test_retrieval_service_uses_hosted_provider_and_preserves_filters_and_citations():
    """RetrievalService uses hosted provider and preserves filters, thresholds, and citations."""
    vec = _unit_vector()
    mock_provider = MagicMock()
    mock_provider.embed_query.return_value = vec

    mock_point = MagicMock()
    mock_point.id = "chunk_1"
    mock_point.score = 0.89
    mock_point.payload = {
        "chunk_id": "chunk_1",
        "video_id": "vid_1",
        "youtube_id": "yt_abc",
        "playlist_id": "pl_123",
        "title": "Binary Search Lecture",
        "chunk_index": 3,
        "start_seconds": 95.0,
        "end_seconds": 170.0,
        "duration_seconds": 75.0,
        "text": "Binary search halves the search interval.",
    }
    mock_vs = MagicMock()
    mock_vs.collection_name = "revision_chunks"
    mock_vs.client.query_points.return_value = MagicMock(points=[mock_point])

    service = RetrievalService(
        settings=_hosted_settings(),
        embedding_service=mock_provider,
        vector_store=mock_vs,
    )

    resp = service.search(
        query="binary search",
        top_k=7,
        score_threshold=0.5,
        playlist_id="pl_123",
        video_id="vid_1",
        youtube_id="yt_abc",
    )

    mock_provider.embed_query.assert_called_once_with("binary search")
    _, kwargs = mock_vs.client.query_points.call_args
    assert kwargs["collection_name"] == "revision_chunks"
    assert kwargs["query"] == vec
    assert kwargs["limit"] == 7
    assert kwargs["score_threshold"] == 0.5
    must_keys = {cond.key: cond.match.value for cond in kwargs["query_filter"].must}
    assert must_keys == {"playlist_id": "pl_123", "video_id": "vid_1", "youtube_id": "yt_abc"}

    assert resp.total_results == 1
    item = resp.results[0]
    assert item.chunk_id == "chunk_1"
    assert item.youtube_url == "https://www.youtube.com/watch?v=yt_abc&t=95"
    assert item.similarity_score == 0.89


def test_retrieval_service_wraps_embedding_errors():
    """EmbeddingError from hosted provider is wrapped as RetrievalError."""
    mock_provider = MagicMock()
    mock_provider.embed_query.side_effect = EmbeddingError("upstream 503")
    mock_vs = MagicMock()

    service = RetrievalService(
        settings=_hosted_settings(),
        embedding_service=mock_provider,
        vector_store=mock_vs,
    )

    with pytest.raises(RetrievalError, match="Embedding generation failed"):
        service.search("test query")


# --------------------------------------------------------------------------
# 4. Import Isolation & Provider Selection Tests
# --------------------------------------------------------------------------


def test_user_hosted_query_path_does_not_import_torch_or_transformers():
    """Importing backend and executing a USER-mode hosted query never loads torch/transformers."""
    script = """
import json, math, sys
from unittest.mock import MagicMock, patch
import httpx
from fastapi.testclient import TestClient
from lectra_core.config import Settings
from lectra_backend.main import create_app

vec = [1.0 / math.sqrt(768)] * 768
settings = Settings(
    app_mode="USER",
    environment="production",
    embedding_provider="hosted",
    embedding_api_url="https://embed.example.com/embed",
    embedding_api_key="hf_token",
    qdrant_url="https://cluster.qdrant.io",
    qdrant_api_key="qdrant_key",
)

mock_point = MagicMock()
mock_point.id = "c1"
mock_point.score = 0.91
mock_point.payload = {
    "chunk_id": "c1",
    "video_id": "v1",
    "youtube_id": "yt1",
    "playlist_id": "p1",
    "title": "Test Video",
    "chunk_index": 0,
    "start_seconds": 10.0,
    "end_seconds": 85.0,
    "duration_seconds": 75.0,
    "text": "Sample lecture content.",
}
mock_qdrant = MagicMock()
mock_qdrant.query_points.return_value = MagicMock(points=[mock_point])

mock_http_resp = MagicMock(status_code=200)
mock_http_resp.json.return_value = {"embedding": vec}
mock_http_client = MagicMock()
mock_http_client.post.return_value = mock_http_resp

with (
    patch("lectra_core.vectorstore.qdrant.QdrantClient", return_value=mock_qdrant),
    patch("lectra_core.embeddings.hosted.httpx.Client", return_value=mock_http_client),
):
    app = create_app(settings=settings)
    with TestClient(app) as client:
        res = client.post("/api/v1/retrieval/search", json={"query": "test", "top_k": 3})
        assert res.status_code == 200, res.text
        assert res.json()["total_results"] == 1

assert "torch" not in sys.modules, "torch was imported during USER hosted query!"
assert "transformers" not in sys.modules, "transformers was imported during USER hosted query!"
"""
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_developer_mode_still_selects_local_embedding_service():
    """DEVELOPER mode dependency selects local EmbeddingService."""
    from lectra_core.embeddings.service import EmbeddingService

    dev_settings = Settings(app_mode="DEVELOPER")
    provider = get_embedding_provider(settings=dev_settings)
    assert isinstance(provider, EmbeddingService)


def test_user_mode_health_checks_hosted_embedding_endpoint():
    """USER mode /api/v1/health checks hosted embedding health and returns 503 on failure."""
    settings = _hosted_settings()
    app = create_app(settings=settings)

    mock_vs = MagicMock()
    mock_vs.is_local = False
    mock_vs.__enter__.return_value = mock_vs
    mock_vs.__exit__.return_value = None
    mock_vs.client.get_collections.return_value = MagicMock()

    with (
        patch("lectra_core.vectorstore.qdrant.QdrantVectorStore", return_value=mock_vs),
        patch(
            "lectra_core.embeddings.hosted.HostedEmbeddingClient.check_health",
            return_value=(True, None),
        ),
    ):
        with TestClient(app) as client:
            res = client.get("/api/v1/health")
            assert res.status_code == 200
            data = res.json()
            assert data["components"]["embedding_provider"] == "hosted"
            assert data["components"]["embedding_configured"] is True
            assert data["components"]["embedding"] == "connected"
            assert "hf_secret_token_123" not in res.text
            assert "embed.example.com" not in res.text

    with (
        patch("lectra_core.vectorstore.qdrant.QdrantVectorStore", return_value=mock_vs),
        patch(
            "lectra_core.embeddings.hosted.HostedEmbeddingClient.check_health",
            return_value=(False, "HTTP 503"),
        ),
    ):
        with TestClient(app) as client:
            res = client.get("/api/v1/health")
            assert res.status_code == 503
            data = res.json()
            assert data["components"]["embedding_configured"] is False
