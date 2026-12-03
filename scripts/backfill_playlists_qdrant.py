#!/usr/bin/env python3
"""One-time, idempotent backfill of SQLite playlist metadata into Qdrant.

Reads existing playlists from the local SQLite database, ensures the vectorless
`revision_playlists` collection exists, and upserts each playlist's metadata
using its SQLite UUID as the deterministic point ID. Does not modify or re-embed
`revision_chunks`.
"""

import argparse
import sys
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

# Ensure core/src is importable when invoked directly
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORE_SRC = PROJECT_ROOT / "core" / "src"
if str(CORE_SRC) not in sys.path:
    sys.path.insert(0, str(CORE_SRC))

from lectra_core.config import Settings, get_settings  # noqa: E402
from lectra_core.db.models import Playlist  # noqa: E402
from lectra_core.db.session import get_engine  # noqa: E402
from lectra_core.logging import get_logger  # noqa: E402
from lectra_core.vectorstore.playlist_metadata import sync_playlist_metadata  # noqa: E402
from lectra_core.vectorstore.qdrant import QdrantVectorStore  # noqa: E402

logger = get_logger("lectra.scripts.backfill_playlists")


def backfill_playlists(
    session: Session,
    vector_store: QdrantVectorStore,
) -> int:
    """Backfill all SQLite playlists into Qdrant `revision_playlists` idempotently.

    Returns the number of playlists synchronized.
    """
    vector_store.ensure_playlists_collection()
    playlists = session.scalars(select(Playlist).order_by(Playlist.created_at.asc())).all()

    synced_count = 0
    for playlist in playlists:
        metadata = sync_playlist_metadata(
            session=session,
            playlist_id=playlist.id,
            vector_store=vector_store,
        )
        if metadata is not None:
            synced_count += 1

    return synced_count


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entry point for playlist metadata backfill."""
    parser = argparse.ArgumentParser(
        description="Backfill SQLite playlist metadata into Qdrant revision_playlists."
    )
    parser.add_argument(
        "--sqlite-path",
        type=Path,
        default=None,
        help="Optional override path to the SQLite database.",
    )
    args = parser.parse_args(argv)

    settings: Settings = get_settings()
    if args.sqlite_path is not None:
        sqlite_resolved = args.sqlite_path.resolve()
        settings = settings.model_copy(
            update={
                "sqlite_path": sqlite_resolved,
                "database_url": f"sqlite:///{sqlite_resolved}",
            }
        )

    engine = get_engine(settings)
    vector_store = QdrantVectorStore(settings=settings)
    try:
        with Session(engine) as session:
            count = backfill_playlists(session=session, vector_store=vector_store)
        logger.info(
            "Playlist metadata backfill completed",
            extra={
                "playlists_synchronized": count,
                "collection": vector_store.playlists_collection_name,
            },
        )
        print(
            f"Synchronized {count} playlist(s) to Qdrant collection "
            f"'{vector_store.playlists_collection_name}'."
        )
        return 0
    finally:
        vector_store.close()


if __name__ == "__main__":
    raise SystemExit(main())
