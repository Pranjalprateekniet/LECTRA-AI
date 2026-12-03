"""Phase 2 tests: Production USER-mode API independence from SQLite."""

import subprocess
import sys
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from lectra_backend.main import create_app
from lectra_core.config import Settings
from lectra_core.db.models import Playlist, Video
from lectra_core.db.session import get_engine, init_db
from qdrant_client import QdrantClient

PLAYLIST_UUID_1 = "3820e00b-81b6-4f34-9e68-011ddc3d9f98"
PLAYLIST_YT_1 = "PLgUwDviBIf0oF6QL8m22w1hIDC1vJ_BHz"
PLAYLIST_UUID_2 = "0fd210e4-904f-4127-b539-130cb1497377"
PLAYLIST_YT_2 = "PLKnIA16_RmvaTbihpo4MtzVm4XOQa0ER0"

EXPECTED_PLAYLIST_FIELDS = {
    "id",
    "youtube_id",
    "url",
    "title",
    "channel_name",
    "video_count",
    "status",
    "discovery_error",
    "created_at",
    "updated_at",
    "completed_count",
    "processing_count",
    "failed_count",
    "thumbnail_url",
}


def _sample_qdrant_playlists():
    return [
        {
            "id": PLAYLIST_UUID_2,
            "youtube_id": PLAYLIST_YT_2,
            "url": f"https://www.youtube.com/playlist?list={PLAYLIST_YT_2}",
            "title": "Generative AI using LangChain",
            "channel_name": "CampusX",
            "video_count": 20,
            "status": "DISCOVERY_COMPLETED",
            "discovery_error": None,
            "created_at": "2026-11-01T10:00:00+00:00",
            "updated_at": "2026-11-01T10:05:00+00:00",
            "completed_count": 20,
            "processing_count": 0,
            "failed_count": 0,
            "thumbnail_url": "https://i.ytimg.com/vi/abc123/hqdefault.jpg",
        },
        {
            "id": PLAYLIST_UUID_1,
            "youtube_id": PLAYLIST_YT_1,
            "url": f"https://www.youtube.com/playlist?list={PLAYLIST_YT_1}",
            "title": "Strivers A2Z-DSA Course",
            "channel_name": "take U forward",
            "video_count": 314,
            "status": "DISCOVERY_COMPLETED",
            "discovery_error": None,
            "created_at": "2026-10-30T10:00:00+00:00",
            "updated_at": "2026-10-30T12:00:00+00:00",
            "completed_count": 300,
            "processing_count": 0,
            "failed_count": 14,
            "thumbnail_url": "https://i.ytimg.com/vi/xyz789/hqdefault.jpg",
        },
    ]


# --------------------------------------------------------------------------
# 1. Startup & Lazy Import Tests
# --------------------------------------------------------------------------


def test_user_mode_startup_skips_init_db_and_ensure_directories(tmp_path):
    """USER mode startup does not call init_db or ensure_directories."""
    user_settings = Settings(
        app_mode="USER",
        environment="production",
        sqlite_path=tmp_path / "nonexistent_dir" / "prod.db",
        database_url=f"sqlite:///{tmp_path / 'nonexistent_dir' / 'prod.db'}",
        qdrant_url="https://example-cluster.qdrant.io",
        qdrant_api_key="test-key",
    )

    with (
        patch("lectra_core.db.session.init_db") as mock_init_db,
        patch.object(Settings, "ensure_directories") as mock_ensure_dirs,
    ):
        app = create_app(settings=user_settings)
        with TestClient(app) as client:
            res = client.get("/")
            assert res.status_code == 200

        mock_init_db.assert_not_called()
        mock_ensure_dirs.assert_not_called()
        assert not (tmp_path / "nonexistent_dir").exists()


def test_developer_mode_startup_calls_init_db_and_ensure_directories(tmp_path):
    """DEVELOPER mode startup still calls ensure_directories and init_db."""
    dev_settings = Settings(
        app_mode="DEVELOPER",
        environment="development",
        data_dir=tmp_path,
        sqlite_path=tmp_path / "dev.db",
        database_url=f"sqlite:///{tmp_path / 'dev.db'}",
        artifacts_dir=tmp_path / "artifacts",
        temp_audio_dir=tmp_path / "temp_audio",
        model_cache_dir=tmp_path / "models",
        argos_packages_dir=tmp_path / "argos",
    )

    with (
        patch("lectra_core.db.session.init_db") as mock_init_db,
        patch.object(Settings, "ensure_directories") as mock_ensure_dirs,
    ):
        app = create_app(settings=dev_settings)
        with TestClient(app):
            pass

        mock_ensure_dirs.assert_called_once()
        mock_init_db.assert_called_once_with(settings=dev_settings)


def test_importing_backend_main_does_not_eagerly_import_torch_or_transformers():
    """Importing lectra_backend.main does not load torch or transformers."""
    code = (
        "import sys; "
        "import lectra_backend.main; "
        "assert 'torch' not in sys.modules, 'torch eagerly imported'; "
        "assert 'transformers' not in sys.modules, 'transformers eagerly imported'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


# --------------------------------------------------------------------------
# 2. Playlist API Tests (USER vs DEVELOPER)
# --------------------------------------------------------------------------


def test_user_mode_lists_playlists_from_qdrant_without_sqlite(tmp_path):
    """USER mode GET /api/v1/playlists reads from Qdrant and does not call get_db_session."""
    user_settings = Settings(
        app_mode="USER",
        environment="production",
        qdrant_url="https://example-cluster.qdrant.io",
        qdrant_api_key="test-key",
    )
    app = create_app(settings=user_settings)
    sample_records = _sample_qdrant_playlists()

    mock_vs = MagicMock()
    mock_vs.__enter__.return_value = mock_vs
    mock_vs.__exit__.return_value = None
    mock_vs.list_playlists.return_value = sample_records

    with (
        patch("lectra_core.vectorstore.qdrant.QdrantVectorStore", return_value=mock_vs),
        patch("lectra_backend.dependencies.get_db_session") as mock_get_db,
    ):
        with TestClient(app) as client:
            res = client.get("/api/v1/playlists")

    assert res.status_code == 200
    data = res.json()
    assert len(data) == 2
    assert [item["id"] for item in data] == [PLAYLIST_UUID_2, PLAYLIST_UUID_1]
    assert set(data[0].keys()) == EXPECTED_PLAYLIST_FIELDS
    mock_vs.list_playlists.assert_called_once()
    mock_get_db.assert_not_called()


def test_user_mode_get_playlist_by_uuid_and_youtube_id(tmp_path):
    """USER mode GET /api/v1/playlists/{id} works by UUID and YouTube ID, 404 when missing."""
    user_settings = Settings(
        app_mode="USER",
        environment="production",
        qdrant_url="https://example-cluster.qdrant.io",
        qdrant_api_key="test-key",
    )
    app = create_app(settings=user_settings)

    mem_qdrant = QdrantClient(":memory:")
    from lectra_core.vectorstore.qdrant import QdrantVectorStore

    store = QdrantVectorStore(settings=user_settings, client=mem_qdrant)
    store.close = MagicMock()
    for rec in _sample_qdrant_playlists():
        store.upsert_playlist_metadata(rec)

    try:
        with (
            patch("lectra_core.vectorstore.qdrant.QdrantVectorStore", return_value=store),
            patch("lectra_backend.dependencies.get_db_session") as mock_get_db,
        ):
            with TestClient(app) as client:
                r_uuid = client.get(f"/api/v1/playlists/{PLAYLIST_UUID_1}")
                assert r_uuid.status_code == 200
                assert r_uuid.json()["youtube_id"] == PLAYLIST_YT_1
                assert set(r_uuid.json().keys()) == EXPECTED_PLAYLIST_FIELDS

                r_yt = client.get(f"/api/v1/playlists/{PLAYLIST_YT_2}")
                assert r_yt.status_code == 200
                assert r_yt.json()["id"] == PLAYLIST_UUID_2

                r_missing = client.get("/api/v1/playlists/nonexistent-id")
                assert r_missing.status_code == 404

            mock_get_db.assert_not_called()
    finally:
        mem_qdrant.close()


def test_user_mode_playlists_returns_503_when_qdrant_unavailable():
    """USER mode GET /api/v1/playlists and /{id} return 503 when Qdrant raises an error."""
    user_settings = Settings(
        app_mode="USER",
        environment="production",
        qdrant_url="https://example-cluster.qdrant.io",
        qdrant_api_key="test-key",
    )
    app = create_app(settings=user_settings)

    mock_vs = MagicMock()
    mock_vs.__enter__.return_value = mock_vs
    mock_vs.__exit__.return_value = None
    mock_vs.list_playlists.side_effect = ConnectionError("Qdrant unreachable")
    mock_vs.get_playlist.side_effect = ConnectionError("Qdrant unreachable")

    with patch("lectra_core.vectorstore.qdrant.QdrantVectorStore", return_value=mock_vs):
        with TestClient(app) as client:
            r_list = client.get("/api/v1/playlists")
            assert r_list.status_code == 503

            r_get = client.get(f"/api/v1/playlists/{PLAYLIST_UUID_1}")
            assert r_get.status_code == 503


def test_developer_mode_playlists_still_uses_sqlite(tmp_path):
    """DEVELOPER mode GET /api/v1/playlists and /{id} continue using SQLite."""
    db_file = tmp_path / "dev_playlists.db"
    dev_settings = Settings(
        app_mode="DEVELOPER",
        data_dir=tmp_path,
        sqlite_path=db_file,
        database_url=f"sqlite:///{db_file}",
        artifacts_dir=tmp_path / "artifacts",
        temp_audio_dir=tmp_path / "temp_audio",
        model_cache_dir=tmp_path / "models",
        argos_packages_dir=tmp_path / "argos",
    )
    engine = get_engine(dev_settings)
    init_db(engine=engine, settings=dev_settings)

    from sqlalchemy.orm import Session

    with Session(engine) as session:
        pl = Playlist(
            id=PLAYLIST_UUID_1,
            youtube_id=PLAYLIST_YT_1,
            url=f"https://www.youtube.com/playlist?list={PLAYLIST_YT_1}",
            title="SQLite Playlist",
            video_count=1,
            status="DISCOVERY_COMPLETED",
        )
        session.add(pl)
        session.flush()
        session.add(
            Video(
                playlist_id=pl.id,
                youtube_id="vid_dev_1",
                title="Dev Video",
                url="https://www.youtube.com/watch?v=vid_dev_1",
                position=0,
                status="INDEXED",
            )
        )
        session.commit()

    app = create_app(settings=dev_settings)
    with TestClient(app) as client:
        r_list = client.get("/api/v1/playlists")
        assert r_list.status_code == 200
        assert len(r_list.json()) == 1
        assert r_list.json()[0]["title"] == "SQLite Playlist"
        assert r_list.json()[0]["completed_count"] == 1

        r_get = client.get(f"/api/v1/playlists/{PLAYLIST_UUID_1}")
        assert r_get.status_code == 200
        assert r_get.json()["id"] == PLAYLIST_UUID_1


# --------------------------------------------------------------------------
# 3. Administrative Endpoint Protection Tests
# --------------------------------------------------------------------------


def test_user_mode_blocks_all_admin_and_job_routes_without_opening_sqlite():
    """All administrative playlist and job routes return 403 in USER mode without SQLite."""
    user_settings = Settings(
        app_mode="USER",
        environment="production",
        qdrant_url="https://example-cluster.qdrant.io",
        qdrant_api_key="test-key",
    )
    app = create_app(settings=user_settings)

    with patch("lectra_backend.dependencies.get_db_session") as mock_get_db:
        with TestClient(app) as client:
            admin_requests = [
                ("GET", f"/api/v1/playlists/{PLAYLIST_UUID_1}/status", None),
                ("GET", f"/api/v1/playlists/{PLAYLIST_UUID_1}/videos", None),
                ("GET", f"/api/v1/playlists/{PLAYLIST_UUID_1}/activity", None),
                (
                    "POST",
                    "/api/v1/playlists",
                    {"url": f"https://www.youtube.com/playlist?list={PLAYLIST_YT_1}"},
                ),
                ("POST", f"/api/v1/playlists/{PLAYLIST_UUID_1}/retry", None),
                ("POST", "/api/v1/playlists/videos/vid_123/retry", None),
                ("DELETE", f"/api/v1/playlists/{PLAYLIST_UUID_1}/videos/vid_123", None),
                ("GET", "/api/v1/jobs/job_123", None),
            ]
            for method, path, body in admin_requests:
                resp = client.request(method, path, json=body)
                assert resp.status_code == 403, (
                    f"Expected 403 for {method} {path}, got {resp.status_code}"
                )

        mock_get_db.assert_not_called()


# --------------------------------------------------------------------------
# 4. Health Endpoint Tests
# --------------------------------------------------------------------------


def test_user_mode_health_checks_qdrant_cloud_without_sqlite():
    """USER mode /api/v1/health checks Qdrant Cloud connectivity and does not use SQLite."""
    user_settings = Settings(
        app_mode="USER",
        environment="production",
        qdrant_url="https://example-cluster.qdrant.io",
        qdrant_api_key="test-key",
    )
    app = create_app(settings=user_settings)

    mock_vs = MagicMock()
    mock_vs.is_local = False
    mock_vs.__enter__.return_value = mock_vs
    mock_vs.__exit__.return_value = None
    mock_vs.client.get_collections.return_value = MagicMock()

    with (
        patch("lectra_core.vectorstore.qdrant.QdrantVectorStore", return_value=mock_vs),
        patch("lectra_backend.dependencies.get_db_session") as mock_get_db,
    ):
        with TestClient(app) as client:
            root_res = client.get("/")
            assert root_res.status_code == 200

            res = client.get("/api/v1/health")
            assert res.status_code == 200
            data = res.json()
            assert data["status"] == "ok"
            assert data["app_mode"] == "USER"
            assert data["database"] == "not_used"
            assert data["components"]["qdrant_configured"] is True
            assert data["components"]["qdrant_mode"] == "cloud"
            assert data["components"]["qdrant"] == "connected"

        mock_vs.client.get_collections.assert_called_once()
        mock_get_db.assert_not_called()


def test_user_mode_health_returns_503_when_qdrant_unavailable():
    """USER mode /api/v1/health returns 503 when Qdrant connectivity check fails."""
    user_settings = Settings(
        app_mode="USER",
        environment="production",
        qdrant_url="https://example-cluster.qdrant.io",
        qdrant_api_key="test-key",
    )
    app = create_app(settings=user_settings)

    mock_vs = MagicMock()
    mock_vs.is_local = False
    mock_vs.__enter__.return_value = mock_vs
    mock_vs.__exit__.return_value = None
    mock_vs.client.get_collections.side_effect = ConnectionError("Qdrant down")

    with patch("lectra_core.vectorstore.qdrant.QdrantVectorStore", return_value=mock_vs):
        with TestClient(app) as client:
            res = client.get("/api/v1/health")
            assert res.status_code == 503
            data = res.json()
            assert data["status"] == "degraded"
            assert data["components"]["qdrant_configured"] is False
            assert "error:" in data["components"]["qdrant"]


def test_user_mode_health_with_retrieval_api_url():
    """USER mode /api/v1/health probes hosted retrieval /health when RETRIEVAL_API_URL is set."""
    user_settings = Settings(
        app_mode="USER",
        environment="production",
        qdrant_url=None,
        qdrant_api_key=None,
        retrieval_api_url="https://api.revisionrag.com/api/v1/retrieve",
    )
    app = create_app(settings=user_settings)

    with patch(
        "lectra_backend.api.v1.health.httpx.get",
        return_value=MagicMock(status_code=200),
    ) as mock_http_get:
        with TestClient(app) as client:
            res = client.get("/api/v1/health")
            assert res.status_code == 200
            data = res.json()
            assert data["components"]["qdrant_mode"] == "remote"
            assert data["components"]["retrieval_api_configured"] is True
            assert data["components"]["retrieval_api"] == "connected"

    mock_http_get.assert_called_once_with("https://api.revisionrag.com/health", timeout=5.0)


# --------------------------------------------------------------------------
# 5. CORS & Rate Limiting Tests
# --------------------------------------------------------------------------


def test_cors_origins_validation_and_middleware():
    """Verify CORS_ORIGINS rejects wildcards and allows configured Vercel + localhost origins."""
    import pytest

    with pytest.raises(ValueError, match="wildcard"):
        Settings(cors_origins="*")

    with pytest.raises(ValueError, match="http:// or https://"):
        Settings(cors_origins="lectra-ai.vercel.app")

    prod_settings = Settings(
        app_mode="USER",
        environment="production",
        cors_origins="https://lectra-ai.vercel.app/, https://custom.example.com",
    )
    assert prod_settings.cors_origins == [
        "https://lectra-ai.vercel.app",
        "https://custom.example.com",
    ]

    app = create_app(settings=prod_settings)
    with TestClient(app) as client:
        # Allowed production Vercel origin
        res_vercel = client.options(
            "/api/v1/health",
            headers={
                "Origin": "https://lectra-ai.vercel.app",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert res_vercel.headers.get("access-control-allow-origin") == (
            "https://lectra-ai.vercel.app"
        )

        # Allowed localhost origin
        res_local = client.options(
            "/api/v1/health",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert res_local.headers.get("access-control-allow-origin") == "http://localhost:3000"

        # Disallowed origin
        res_bad = client.options(
            "/api/v1/health",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert "access-control-allow-origin" not in res_bad.headers


def test_query_and_answers_rate_limiting():
    """Verify POST /api/v1/answers/generate and /api/v1/query enforce per-minute rate limits."""
    from lectra_backend.dependencies import get_generation_service
    from lectra_core.generation.schemas import AnswerResponse

    settings = Settings(
        app_mode="USER",
        environment="production",
        rate_limit_enabled=True,
        rate_limit_per_minute=2,
        rate_limit_per_hour=10,
    )
    app = create_app(settings=settings)
    mock_gen = MagicMock()
    mock_gen.generate_answer.return_value = AnswerResponse(
        status="insufficient_context",
        answer="Insufficient context.",
        citations=[],
    )
    app.dependency_overrides[get_generation_service] = lambda: mock_gen

    with TestClient(app) as client:
        r1 = client.post("/api/v1/answers/generate", json={"query": "first"})
        assert r1.status_code == 200

        r2 = client.post("/api/v1/query", json={"query": "second"})
        assert r2.status_code == 200

        r3 = client.post("/api/v1/query", json={"query": "third"})
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers
        assert "Rate limit exceeded" in r3.json()["detail"]
