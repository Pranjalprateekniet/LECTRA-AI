"""Unit and API integration tests for real-time SSE answer streaming."""

import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from lectra_backend.dependencies import get_generation_service
from lectra_backend.main import create_app
from lectra_core.config import Settings
from lectra_core.generation.exceptions import (
    GroqAuthError,
    GroqRateLimitError,
    GroqTimeoutError,
)
from lectra_core.generation.groq_client import GroqClient
from lectra_core.generation.schemas import CitationItem, GenerationRequest
from lectra_core.generation.service import GenerationService
from lectra_core.retrieval.schemas import SearchResponse, SearchResultItem


def _parse_sse_frames(raw_text: str) -> list[tuple[str, dict]]:
    """Parse raw SSE text into (event_name, json_payload) pairs."""
    frames: list[tuple[str, dict]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


@pytest.fixture
def api_client(tmp_path):
    """TestClient fixture with mocked generation dependency."""
    mock_service = MagicMock()
    db_file = tmp_path / "test_answers_stream.db"
    settings = Settings(
        database_url=f"sqlite:///{db_file}",
        data_dir=tmp_path,
        environment="testing",
        rate_limit_enabled=False,
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_generation_service] = lambda: mock_service

    with TestClient(app) as client:
        yield client, mock_service


def test_stream_answer_success_and_headers(api_client):
    """Verify /api/v1/answers/stream emits incremental tokens, citations, and SSE headers."""
    client, mock_service = api_client
    citation = CitationItem(
        source_id="S1",
        video_title="N meetings In One Room | Greedy Algorithm",
        youtube_id="II6ziNnub1Q",
        chunk_index=5,
        start_seconds=439.9,
        end_seconds=528.6,
        youtube_url="https://www.youtube.com/watch?v=II6ziNnub1Q&t=439",
        text="Sort meetings by end time.",
    )

    def fake_stream(_req):
        yield {"event": "token", "data": {"delta": "Sort meetings "}}
        yield {"event": "token", "data": {"delta": "by finish time [S1]."}}
        yield {
            "event": "complete",
            "data": {
                "status": "answered",
                "answer": "Sort meetings by finish time [S1].",
                "citations": [citation.model_dump()],
            },
        }

    mock_service.stream_answer.side_effect = fake_stream

    with client.stream(
        "POST",
        "/api/v1/answers/stream",
        json={"query": "How do you select maximum non-overlapping meetings?"},
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers.get("x-accel-buffering") == "no"
        assert "no-cache" in resp.headers.get("cache-control", "")
        raw = resp.read().decode("utf-8")

    frames = _parse_sse_frames(raw)
    assert [f[0] for f in frames] == ["token", "token", "complete"]
    assert frames[0][1]["delta"] == "Sort meetings "
    assert frames[1][1]["delta"] == "by finish time [S1]."
    assert frames[2][1]["status"] == "answered"
    assert len(frames[2][1]["citations"]) == 1
    assert frames[2][1]["citations"][0]["youtube_url"].endswith("&t=439")


def test_stream_answer_long_incremental_tokens(api_client):
    """Verify long multi-chunk streams emit all deltas in order before completion."""
    client, mock_service = api_client
    deltas = [f"chunk-{i} " for i in range(40)]

    def fake_long_stream(_req):
        for d in deltas:
            yield {"event": "token", "data": {"delta": d}}
        yield {
            "event": "complete",
            "data": {
                "status": "answered",
                "answer": "".join(deltas).strip(),
                "citations": [],
            },
        }

    mock_service.stream_answer.side_effect = fake_long_stream

    res = client.post("/api/v1/answers/stream", json={"query": "Explain greedy algorithms"})
    assert res.status_code == 200
    frames = _parse_sse_frames(res.text)
    token_frames = [f for f in frames if f[0] == "token"]
    assert len(token_frames) == 40
    assert "".join(f[1]["delta"] for f in token_frames) == "".join(deltas)
    assert frames[-1][0] == "complete"


@pytest.mark.parametrize(
    ("exc_cls", "expected_code"),
    [
        (GroqRateLimitError, "rate_limit_exceeded"),
        (GroqTimeoutError, "llm_timeout"),
        (GroqAuthError, "llm_auth_error"),
    ],
)
def test_stream_answer_error_events(api_client, exc_cls, expected_code):
    """Verify Groq domain errors emit structured SSE error events."""
    client, mock_service = api_client

    def failing_stream(_req):
        raise exc_cls("provider failure")
        yield  # pragma: no cover

    mock_service.stream_answer.side_effect = failing_stream

    res = client.post("/api/v1/answers/stream", json={"query": "Test query"})
    assert res.status_code == 200
    frames = _parse_sse_frames(res.text)
    assert len(frames) == 1
    assert frames[0][0] == "error"
    assert frames[0][1]["code"] == expected_code
    assert frames[0][1]["detail"]


def test_stream_answer_concurrent_requests(api_client):
    """Verify concurrent streaming requests do not cross-talk."""
    client, mock_service = api_client

    def fake_stream(req):
        yield {"event": "token", "data": {"delta": f"ans:{req.query}"}}
        yield {
            "event": "complete",
            "data": {"status": "answered", "answer": f"ans:{req.query}", "citations": []},
        }

    mock_service.stream_answer.side_effect = fake_stream
    results: dict[str, list[tuple[str, dict]]] = {}

    def run_req(q: str):
        r = client.post("/api/v1/answers/stream", json={"query": q})
        results[q] = _parse_sse_frames(r.text)

    t1 = threading.Thread(target=run_req, args=("query-one",))
    t2 = threading.Thread(target=run_req, args=("query-two",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert results["query-one"][0][1]["delta"] == "ans:query-one"
    assert results["query-two"][0][1]["delta"] == "ans:query-two"


def test_stream_answer_user_mode_allowed(tmp_path):
    """Verify /api/v1/answers/stream remains accessible in APP_MODE=USER."""
    settings = Settings(
        app_mode="USER",
        database_url=f"sqlite:///{tmp_path}/user.db",
        data_dir=tmp_path,
        environment="testing",
        rate_limit_enabled=False,
    )
    mock_service = MagicMock()
    mock_service.stream_answer.return_value = iter(
        [
            {"event": "token", "data": {"delta": "Hello"}},
            {
                "event": "complete",
                "data": {"status": "insufficient_context", "answer": "Hello", "citations": []},
            },
        ]
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_generation_service] = lambda: mock_service

    with TestClient(app) as client:
        res = client.post("/api/v1/answers/stream", json={"query": "Binary search"})
        assert res.status_code == 200
        frames = _parse_sse_frames(res.text)
        assert frames[0][0] == "token"
        assert frames[1][0] == "complete"


def test_generation_service_stream_answer_empty_retrieval(tmp_path):
    """Verify GenerationService.stream_answer handles empty retrieval gracefully."""
    mock_retrieval = MagicMock()
    mock_retrieval.search.return_value = SearchResponse(query="unknown", total_results=0, results=[])
    mock_groq = MagicMock()

    settings = Settings(database_url=f"sqlite:///{tmp_path}/s.db", data_dir=tmp_path)
    service = GenerationService(
        settings=settings,
        retrieval_service=mock_retrieval,
        groq_client=mock_groq,
    )

    events = list(service.stream_answer(GenerationRequest(query="unknown topic")))
    assert [e["event"] for e in events] == ["token", "complete"]
    assert events[1]["data"]["status"] == "insufficient_context"
    assert events[1]["data"]["citations"] == []
    mock_groq.stream_chat_completion.assert_not_called()


def test_generation_service_stream_answer_yields_incrementally_and_synthesizes_citations(tmp_path):
    """Verify first token yields before stream ends and citations are validated at completion."""
    chunk = SearchResultItem(
        chunk_id="chunk-1",
        similarity_score=0.9,
        text="Fractional knapsack sorts items by value per weight.",
        video_id="vid-1",
        playlist_id="pl-1",
        youtube_id="1bCwtgn3pd0",
        video_title="Fractional Knapsack",
        chunk_index=2,
        start_seconds=60.0,
        end_seconds=120.0,
        duration_seconds=60.0,
        youtube_url="https://www.youtube.com/watch?v=1bCwtgn3pd0&t=60",
    )
    mock_retrieval = MagicMock()
    mock_retrieval.search.return_value = SearchResponse(
        query="fractional knapsack", total_results=1, results=[chunk]
    )

    second_chunk_gate = threading.Event()

    def controlled_groq_stream(**_kwargs):
        yield "Sort by value/weight ratio "
        second_chunk_gate.wait(timeout=1.0)
        yield "and take fractions [S1]."

    mock_groq = MagicMock()
    mock_groq.stream_chat_completion.side_effect = controlled_groq_stream

    settings = Settings(database_url=f"sqlite:///{tmp_path}/s2.db", data_dir=tmp_path)
    service = GenerationService(
        settings=settings,
        retrieval_service=mock_retrieval,
        groq_client=mock_groq,
    )

    stream = service.stream_answer(GenerationRequest(query="Explain fractional knapsack"))
    first_event = next(stream)
    assert first_event == {"event": "token", "data": {"delta": "Sort by value/weight ratio "}}

    # Release second token only after verifying first token arrived before completion
    second_chunk_gate.set()
    remaining = list(stream)
    assert remaining[0] == {"event": "token", "data": {"delta": "and take fractions [S1]."}}
    assert remaining[1]["event"] == "complete"
    assert remaining[1]["data"]["status"] == "answered"
    assert len(remaining[1]["data"]["citations"]) == 1
    assert remaining[1]["data"]["citations"][0]["source_id"] == "S1"
    assert remaining[1]["data"]["citations"][0]["start_seconds"] == 60.0


def test_groq_client_stream_chat_completion_closes_on_early_exit(tmp_path):
    """Verify GroqClient.stream_chat_completion closes underlying stream if consumer aborts."""

    class FakeStream:
        def __init__(self):
            self.closed = False
            self._items = [
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="A"))]),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="B"))]),
            ]
            self._idx = 0

        def __iter__(self):
            return self

        def __next__(self):
            if self._idx >= len(self._items):
                raise StopIteration
            item = self._items[self._idx]
            self._idx += 1
            return item

        def close(self):
            self.closed = True

    fake_stream = FakeStream()
    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.return_value = fake_stream

    settings = Settings(
        database_url=f"sqlite:///{tmp_path}/g.db",
        data_dir=tmp_path,
        groq_api_key="test-key",
    )
    client = GroqClient(settings=settings, client=mock_sdk)
    gen = client.stream_chat_completion(messages=[{"role": "user", "content": "hi"}])

    assert next(gen) == "A"
    gen.close()
    assert fake_stream.closed is True
