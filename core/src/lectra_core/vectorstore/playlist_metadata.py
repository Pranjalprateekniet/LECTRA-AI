"""Playlist metadata calculation and Qdrant synchronization helpers."""

from typing import Any, Dict, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from lectra_core.config import Settings, get_settings
from lectra_core.db.models import Playlist, Video
from lectra_core.logging import get_logger
from lectra_core.vectorstore.qdrant import QdrantVectorStore

logger = get_logger("lectra.vectorstore.playlist_metadata")


def build_playlist_metadata(session: Session, playlist_id: str) -> Optional[Dict[str, Any]]:
    """Build playlist metadata payload from SQLite records.

    Returns None if the playlist does not exist in SQLite.
    """
    playlist = session.get(Playlist, playlist_id)
    if playlist is None:
        return None

    rows = session.execute(
        select(Video.status, func.count(Video.id))
        .where(Video.playlist_id == playlist.id)
        .group_by(Video.status)
    ).all()
    status_map = {status: count for status, count in rows}

    completed_count = int(status_map.get("INDEXED", 0))
    failed_count = int(
        status_map.get("FAILED", 0)
        + status_map.get("SKIPPED_UNAVAILABLE", 0)
        + status_map.get("DISCOVERY_FAILED", 0)
    )
    processing_count = int(
        status_map.get("IN_PROGRESS", 0)
        + status_map.get("TRANSCRIPT_READY", 0)
        + status_map.get("ENGLISH_READY", 0)
        + status_map.get("CHUNKED", 0)
    )

    first_video = session.scalars(
        select(Video)
        .where(Video.playlist_id == playlist.id)
        .order_by(Video.position.asc())
        .limit(1)
    ).first()
    thumbnail_url = (
        f"https://i.ytimg.com/vi/{first_video.youtube_id}/hqdefault.jpg"
        if first_video is not None
        else None
    )

    return {
        "id": playlist.id,
        "youtube_id": playlist.youtube_id,
        "url": playlist.url,
        "title": playlist.title,
        "channel_name": playlist.channel_name,
        "video_count": int(playlist.video_count),
        "status": playlist.status,
        "discovery_error": playlist.discovery_error,
        "created_at": playlist.created_at.isoformat() if playlist.created_at else None,
        "updated_at": playlist.updated_at.isoformat() if playlist.updated_at else None,
        "completed_count": completed_count,
        "processing_count": processing_count,
        "failed_count": failed_count,
        "thumbnail_url": thumbnail_url,
    }


def sync_playlist_metadata(
    session: Session,
    playlist_id: str,
    vector_store: Optional[QdrantVectorStore] = None,
    settings: Optional[Settings] = None,
) -> Optional[Dict[str, Any]]:
    """Compute playlist metadata from SQLite and upsert it to Qdrant."""
    metadata = build_playlist_metadata(session, playlist_id)
    if metadata is None:
        logger.warning(
            "Cannot sync playlist metadata: playlist not found in SQLite",
            extra={"playlist_id": playlist_id},
        )
        return None

    store = vector_store or QdrantVectorStore(settings=settings or get_settings())
    store.upsert_playlist_metadata(metadata)
    logger.info(
        "Synchronized playlist metadata to Qdrant",
        extra={
            "playlist_id": playlist_id,
            "youtube_id": metadata["youtube_id"],
            "completed_count": metadata["completed_count"],
        },
    )
    return metadata
