#!/usr/bin/env python3
"""Validate vector parity between local EmbeddingService and HostedEmbeddingClient.

Does NOT modify Qdrant. Note that minor numerical differences (e.g., 1e-6 to 1e-4)
can occur across hardware (CPU vs CUDA), PyTorch versions, and inference runtimes.
Any failure below the acceptance threshold (cosine >= 0.9999, norm within 1.0 +/- 1e-5)
should be investigated before switching production traffic.
"""

import argparse
import json
import math
import sys
from pathlib import Path
from typing import List, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORE_SRC = PROJECT_ROOT / "core" / "src"
if str(CORE_SRC) not in sys.path:
    sys.path.insert(0, str(CORE_SRC))

from lectra_core.config import get_settings  # noqa: E402
from lectra_core.embeddings.base import EXPECTED_EMBEDDING_DIM  # noqa: E402
from lectra_core.embeddings.hosted import HostedEmbeddingClient  # noqa: E402
from lectra_core.embeddings.service import EmbeddingService  # noqa: E402

COSINE_THRESHOLD = 0.9999
NORM_TOLERANCE = 1e-5

DEFAULT_QUERIES = [
    "Explain binary search time complexity and edge cases.",
    "How does LangChain PromptTemplate format variables?",
    "What is the greedy approach for N meetings in one room?",
    "How do RetrievalQA chains combine retriever and LLM?",
    "Compare merge sort and quick sort space complexity.",
]


def l2_norm(vec: Sequence[float]) -> float:
    return math.sqrt(sum(float(x) * float(x) for x in vec))


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    na = l2_norm(a)
    nb = l2_norm(b)
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def load_queries(queries_file: Optional[Path]) -> List[str]:
    if queries_file is None:
        return list(DEFAULT_QUERIES)
    data = json.loads(queries_file.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [str(q["query"] if isinstance(q, dict) else q) for q in data]
    raise ValueError("Queries JSON file must contain a list of strings or {'query': ...} objects.")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare local EmbeddingGemma 2 vectors against HostedEmbeddingClient."
    )
    parser.add_argument(
        "--queries-file",
        type=Path,
        default=None,
        help="Optional JSON file containing test queries.",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    queries = load_queries(args.queries_file)

    local_service = EmbeddingService(settings=settings)
    hosted_client = HostedEmbeddingClient(settings=settings)

    passed = 0
    failed = 0

    try:
        for idx, query in enumerate(queries, start=1):
            local_vec = local_service.embed_query(query)
            hosted_vec = hosted_client.embed_query(query)

            local_dim = len(local_vec)
            hosted_dim = len(hosted_vec)
            local_norm = l2_norm(local_vec)
            hosted_norm = l2_norm(hosted_vec)
            cos_sim = cosine_similarity(local_vec, hosted_vec)

            ok = (
                local_dim == EXPECTED_EMBEDDING_DIM
                and hosted_dim == EXPECTED_EMBEDDING_DIM
                and abs(local_norm - 1.0) <= NORM_TOLERANCE
                and abs(hosted_norm - 1.0) <= NORM_TOLERANCE
                and cos_sim >= COSINE_THRESHOLD
            )
            status_label = "PASS" if ok else "FAIL"
            if ok:
                passed += 1
            else:
                failed += 1

            print(
                f"[{status_label}] Query {idx}: dim=({local_dim},{hosted_dim}) "
                f"norm=({local_norm:.6f},{hosted_norm:.6f}) cosine={cos_sim:.6f} | {query[:60]}"
            )
    finally:
        local_service.close()
        hosted_client.close()

    print(
        f"\nSummary: {passed} passed, {failed} failed out of {len(queries)} queries "
        f"(threshold: cosine >= {COSINE_THRESHOLD}, norm within 1.0 +/- {NORM_TOLERANCE})."
    )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
