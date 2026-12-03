"""Unit tests for Qdrant playlist metadata storage, sync, backfill, and USER-mode routing."""

import sys
import types
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from lectra_core.config import Settings
from lectra_core.db.models import Playlist, Video
from lectra_core.db.session import get_engine, init_db
from lectra_core.vectorstore.playlist_metadata import (
    build_playlist_metadata,
    sync_playlist_metadata,
)
from lectra_core.vectorstore.qdrant import (
    PLAYLISTS_COLLECTION_NAME,
    IncompatibleCollectionError,
    QdrantVectorStore,
    close_local_qdrant_clients,
)
from lectra_core.worker import INDEX_PLAYLIST_JOB_TYPE, INDEX_VIDEO_JOB_TYPE, IngestionWorker
from qdrant_client import QdrantClient, models
from sqlalchemy.orm import Session

from scripts.backfill_playlists_qdrant import backfill_playlists

PLAYLIST_ID_1 = "3820e00b-81b6-4f34-9e68-011ddc3d9f98"
PLAYLIST_ID_2 = "0fd210e4-904f-4127-b539-130cb1497377"


@pytest.fixture
def sqlite_env(tmp_path):
    """Temporary SQLite database with two playlists and videos for metadata tests."""
    db_file = tmp_path / "test_playlists_qdrant.db"
    settings = Settings(
        database_url=f"sqlite:///{db_file}",
        sqlite_path=db_file,
        data_dir=tmp_path,
        artifacts_dir=tmp_path / "artifacts",
        temp_audio_dir=tmp_path / "temp_audio",
        model_cache_dir=tmp_path / "models",
        qdrant_path=tmp_path / "qdrant",
        qdrant_url=None,
        qdrant_api_key=None,
    )
    engine = get_engine(settings)
    init_db(engine=engine, settings=settings)

    with Session(engine) as session:
        pl1 = Playlist(
            id=PLAYLIST_ID_1,
            youtube_id="PLgUwDviBIf0oF6QL8m22w1hIDC1vJ_BHz",
            url="https://www.youtube.com/playlist?list=PLgUwDviBIf0oF6QL8m22w1hIDC1vJ_BHz",
            title="Strivers A2Z-DSA Course",
            channel_name="take U forward",
            video_count=3,
            status="DISCOVERY_COMPLETED",
        )
        pl2 = Playlist(
            id=PLAYLIST_ID_2,
            youtube_id="PLKnIA16_RmvaTbihpo4MtzVm4XOQa0ER0",
            url="https://www.youtube.com/playlist?list=PLKnIA16_RmvaTbihpo4MtzVm4XOQa0ER0",
            title="Generative AI using LangChain",
            channel_name="CampusX",
            video_count=1,
            status="DISCOVERY_COMPLETED",
        )
        session.add_all([pl1, pl2])
        session.flush()

        v1 = Video(
            id="11111111-1111-1111-1111-111111111111",
            playlist_id=PLAYLIST_ID_1,
            youtube_id="yt_vid_1",
            title="Video 1",
            url="https://www.youtube.com/watch?v=yt_vid_1",
            position=0,
            status="INDEXED",
        )
        v2 = Video(
            id="22222222-2222-2222-2222-222222222222",
            playlist_id=PLAYLIST_ID_1,
            youtube_id="yt_vid_2",
            title="Video 2",
            url="https://www.youtube.com/watch?v=yt_vid_2",
            position=1,
            status="CHUNKED",
        )
        v3 = Video(
            id="33333333-3333-3333-3333-333333333333",
            playlist_id=PLAYLIST_ID_1,
            youtube_id="yt_vid_3",
            title="Video 3",
            url="https://www.youtube.com/watch?v=yt_vid_3",
            position=2,
            status="FAILED",
        )
        v4 = Video(
            id="44444444-4444-4444-4444-444444444444",
            playlist_id=PLAYLIST_ID_2,
            youtube_id="yt_vid_4",
            title="Video 4",
            url="https://www.youtube.com/watch?v=yt_vid_4",
            position=0,
            status="INDEXED",
        )
        session.add_all([v1, v2, v3, v4])
        session.commit()
        yield session, settings, engine


def test_ensure_playlists_collection_creates_vectorless_collection():
    """Verify revision_playlists is created vectorless with a KEYWORD index on youtube_id."""
    mock_client = MagicMock()
    mock_client.collection_exists.return_value = False

    store = QdrantVectorStore(settings=Settings(), client=mock_client)
    store.ensure_playlists_collection()

    mock_client.create_collection.assert_called_once_with(
        collection_name=PLAYLISTS_COLLECTION_NAME,
        vectors_config={},
    )
    mock_client.create_payload_index.assert_called_once_with(
        collection_name=PLAYLISTS_COLLECTION_NAME,
        field_name="youtube_id",
        field_schema=models.PayloadSchemaType.KEYWORD,
    )


def test_ensure_playlists_collection_rejects_vectorized_collection():
    """Verify existing collection with vectors raises IncompatibleCollectionError."""
    mock_client = MagicMock()
    mock_client.collection_exists.return_value = True

    mock_info = MagicMock()
    mock_info.config.params.vectors = models.VectorParams(
        size=768, distance=models.Distance.COSINE
    )
    mock_client.get_collection.return_value = mock_info

    store = QdrantVectorStore(settings=Settings(), client=mock_client)
    with pytest.raises(IncompatibleCollectionError, match="must be vectorless"):
        store.ensure_playlists_collection()


def test_upsert_playlist_metadata_uses_deterministic_uuid_and_vectorless_point():
    """Verify upsert_playlist_metadata upserts a vectorless point keyed by playlist UUID."""
    mock_client = MagicMock()
    mock_client.collection_exists.return_value = True
    mock_info = MagicMock()
    mock_info.config.params.vectors = {}
    mock_client.get_collection.return_value = mock_info

    store = QdrantVectorStore(settings=Settings(), client=mock_client)
    payload = {
        "id": PLAYLIST_ID_2,
        "youtube_id": "PLKnIA16_RmvaTbihpo4MtzVm4XOQa0ER0",
        "title": "Generative AI using LangChain",
    }
    store.upsert_playlist_metadata(payload)

    mock_client.upsert.assert_called_once()
    _, kwargs = mock_client.upsert.call_args
    assert kwargs["collection_name"] == PLAYLISTS_COLLECTION_NAME
    assert kwargs["wait"] is True
    points = kwargs["points"]
    assert len(points) == 1
    assert points[0].id == PLAYLIST_ID_2
    assert points[0].vector == {}
    assert points[0].payload == payload


def test_list_playlists_and_get_playlist_with_in_memory_qdrant():
    """Verify list_playlists and get_playlist against a real in-memory QdrantClient."""
    client = QdrantClient(":memory:")
    store = QdrantVectorStore(settings=Settings(), client=client)

    assert store.list_playlists() == []
    assert store.get_playlist(PLAYLIST_ID_1) is None

    store.upsert_playlist_metadata(
        {
            "id": PLAYLIST_ID_1,
            "youtube_id": "PL_1",
            "title": "Playlist 1",
            "created_at": "2026-01-01T00:00:00+00:00",
        }
    )
    store.upsert_playlist_metadata(
        {
            "id": PLAYLIST_ID_2,
            "youtube_id": "PL_2",
            "title": "Playlist 2",
            "created_at": "2026-01-02T00:00:00+00:00",
        }
    )

    listed = store.list_playlists()
    assert len(listed) == 2
    assert [p["id"] for p in listed] == [PLAYLIST_ID_2, PLAYLIST_ID_1]

    by_uuid = store.get_playlist(PLAYLIST_ID_1)
    assert by_uuid is not None
    assert by_uuid["title"] == "Playlist 1"

    by_yt = store.get_playlist("PL_2")
    assert by_yt is not None
    assert by_yt["id"] == PLAYLIST_ID_2

    assert store.get_playlist("nonexistent") is None
    client.close()


def test_idempotent_backfill(sqlite_env):
    """Verify backfill creates revision_playlists, upserts both playlists, and is idempotent."""
    session, settings, _ = sqlite_env
    client = QdrantClient(":memory:")
    store = QdrantVectorStore(settings=settings, client=client)

    first_count = backfill_playlists(session=session, vector_store=store)
    second_count = backfill_playlists(session=session, vector_store=store)

    assert first_count == 2
    assert second_count == 2
    assert not client.collection_exists("revision_chunks")

    playlists = store.list_playlists()
    assert len(playlists) == 2
    by_id = {p["id"]: p for p in playlists}

    p1 = by_id[PLAYLIST_ID_1]
    assert p1["completed_count"] == 1
    assert p1["processing_count"] == 1
    assert p1["failed_count"] == 1
    assert p1["video_count"] == 3
    assert p1["thumbnail_url"] == "https://i.ytimg.com/vi/yt_vid_1/hqdefault.jpg"
    assert set(p1.keys()) == {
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

    p2 = by_id[PLAYLIST_ID_2]
    assert p2["completed_count"] == 1
    assert p2["processing_count"] == 0
    assert p2["failed_count"] == 0
    assert p2["video_count"] == 1
    client.close()


def test_worker_syncs_playlist_metadata_after_video_and_playlist_indexing(sqlite_env):
    """Verify worker synchronizes playlist metadata after video and playlist indexing jobs."""
    session, settings, _ = sqlite_env
    worker = IngestionWorker(settings=settings)

    mock_indexing_service = MagicMock()
    mock_indexing_service.vector_store = MagicMock()

    def fake_index_video(sess, video):
        video.status = "INDEXED"
        sess.flush()
        return MagicMock(status="COMPLETED", error=None)

    mock_indexing_service.index_video.side_effect = fake_index_video

    fake_service_mod = types.ModuleType("lectra_core.vectorstore.service")
    fake_service_mod.IndexingService = MagicMock(return_value=mock_indexing_service)

    with (
        patch.dict(sys.modules, {"lectra_core.vectorstore.service": fake_service_mod}),
        patch("lectra_core.vectorstore.playlist_metadata.sync_playlist_metadata") as mock_sync,
    ):
        # 1. Individual video indexing job
        job_vid = MagicMock(
            job_type=INDEX_VIDEO_JOB_TYPE,
            payload={"video_id": "22222222-2222-2222-2222-222222222222"},
        )
        worker._process_index_video_job(session, job_vid)
        mock_sync.assert_called_once_with(
            session,
            PLAYLIST_ID_1,
            vector_store=mock_indexing_service.vector_store,
            settings=settings,
        )

        # 2. Playlist indexing job
        mock_sync.reset_mock()
        job_pl = MagicMock(
            job_type=INDEX_PLAYLIST_JOB_TYPE,
            payload={"playlist_id": PLAYLIST_ID_1},
        )
        worker._process_index_playlist_job(session, job_pl)
        mock_sync.assert_called_once_with(
            session,
            PLAYLIST_ID_1,
            vector_store=mock_indexing_service.vector_store,
            settings=settings,
        )


def test_video_deletion_syncs_playlist_metadata(sqlite_env):
    """Verify DELETE /api/v1/playlists/{id}/videos/{vid} syncs updated metadata to Qdrant."""
    session, settings, _ = sqlite_env

    # Allow importing lectra_backend.main in environments without torch/groq installed
    extra_modules = {}
    try:
        import torch  # noqa: F401
    except ModuleNotFoundError:
        torch_mod = MagicMock()
        extra_modules["torch"] = torch_mod
        extra_modules["torch.nn"] = torch_mod.nn
        extra_modules["torch.nn.functional"] = torch_mod.nn.functional
        extra_modules["transformers"] = MagicMock()
    try:
        import groq  # noqa: F401
    except ModuleNotFoundError:
        extra_modules["groq"] = MagicMock()

    with patch.dict(sys.modules, extra_modules):
        from lectra_backend.dependencies import get_db_session
        from lectra_backend.main import app

        client_qdrant = QdrantClient(":memory:")
        store = QdrantVectorStore(settings=settings, client=client_qdrant)
        sync_playlist_metadata(session, PLAYLIST_ID_1, vector_store=store)

        app.dependency_overrides[get_db_session] = lambda: session
        api_client = TestClient(app)

        try:
            with (
                patch("lectra_core.config.get_settings", return_value=settings),
                patch(
                    "lectra_core.vectorstore.qdrant.QdrantVectorStore.delete_points_by_video_id"
                ) as mock_del,
                patch(
                    "lectra_core.vectorstore.playlist_metadata.QdrantVectorStore",
                    return_value=store,
                ),
            ):
                res = api_client.delete(
                    f"/api/v1/playlists/{PLAYLIST_ID_1}/videos/11111111-1111-1111-1111-111111111111"
                )

            assert res.status_code == 200
            mock_del.assert_called_once_with("11111111-1111-1111-1111-111111111111")

            synced = store.get_playlist(PLAYLIST_ID_1)
            assert synced is not None
            assert synced["video_count"] == 2
            assert synced["completed_count"] == 0
            assert synced["processing_count"] == 1
            assert synced["failed_count"] == 1
            assert synced["thumbnail_url"] == "https://i.ytimg.com/vi/yt_vid_2/hqdefault.jpg"
        finally:
            app.dependency_overrides.clear()
            client_qdrant.close()


def test_user_mode_uses_remote_qdrant_when_url_and_api_key_configured():
    """In USER mode with QDRANT_URL and QDRANT_API_KEY, QdrantVectorStore uses remote Qdrant."""
    settings = Settings(
        app_mode="USER",
        qdrant_url="https://example-cluster.qdrant.io",
        qdrant_api_key="test-api-key",
    )
    with patch("lectra_core.vectorstore.qdrant.QdrantClient") as mock_qdrant_cls:
        store = QdrantVectorStore(settings=settings)

    assert store.is_local is False
    mock_qdrant_cls.assert_called_once_with(
        url="https://example-cluster.qdrant.io",
        api_key="test-api-key",
        timeout=30,
    )


def test_local_qdrant_behavior_preserved_when_credentials_absent(tmp_path):
    """When remote credentials are absent in USER or DEVELOPER mode, local Qdrant is used."""
    close_local_qdrant_clients()
    try:
        user_settings = Settings(
            app_mode="USER",
            qdrant_path=tmp_path / "qdrant_user",
            qdrant_api_key=None,
        )
        user_store = QdrantVectorStore(settings=user_settings)
        assert user_store.is_local is True

        dev_settings = Settings(
            app_mode="DEVELOPER",
            qdrant_path=tmp_path / "qdrant_dev",
            qdrant_url=None,
            qdrant_api_key=None,
        )
        dev_store = QdrantVectorStore(settings=dev_settings)
        assert dev_store.is_local is True
    finally:
        close_local_qdrant_clients()


def test_build_playlist_metadata_returns_none_for_missing_playlist(sqlite_env):
    """build_playlist_metadata returns None when playlist ID does not exist."""
    session, _, _ = sqlite_env
    assert build_playlist_metadata(session, "missing-playlist-id") is None
