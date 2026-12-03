"""FastAPI endpoints for grounded RAG answer generation."""

import asyncio
import json
import threading
from typing import Any, AsyncGenerator

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from lectra_backend.dependencies import get_generation_service
from lectra_backend.rate_limit import enforce_query_rate_limit
from lectra_core.generation.exceptions import (
    ContextBudgetExceededError,
    GenerationError,
    GroqAuthError,
    GroqClientError,
    GroqModelUnavailableError,
    GroqRateLimitError,
    GroqTimeoutError,
)
from lectra_core.generation.schemas import AnswerResponse, GenerationRequest
from lectra_core.logging import get_logger

logger = get_logger("lectra.backend.api.answers")

router = APIRouter(prefix="/answers", tags=["answers"])


@router.post(
    "/generate",
    response_model=AnswerResponse,
    status_code=status.HTTP_200_OK,
    summary="Generate grounded revision answer with timestamped YouTube citations",
)
def generate_answer(
    request: GenerationRequest,
    service: Any = Depends(get_generation_service),
    _: None = Depends(enforce_query_rate_limit),
) -> AnswerResponse:
    """Accept student question, retrieve context, and generate grounded answer with citations."""
    try:
        return service.generate_answer(request)

    except ValueError as exc:
        logger.warning("Invalid answer generation request", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    except ContextBudgetExceededError as exc:
        logger.warning("Context budget exceeded for generation request", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The question or prompt is too large to fit within the model context budget.",
        ) from exc

    except GroqAuthError as exc:
        logger.error("LLM authentication failure", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LLM service currently unavailable. Please verify provider credentials.",
        ) from exc

    except GroqRateLimitError as exc:
        logger.warning("LLM provider rate limit encountered", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="LLM provider rate limit exceeded. Please retry in a few moments.",
        ) from exc

    except GroqTimeoutError as exc:
        logger.error("LLM provider request timed out", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="LLM provider timed out while generating the answer.",
        ) from exc

    except GroqModelUnavailableError as exc:
        logger.error("Configured LLM model is unavailable", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The configured LLM model is currently unavailable on the provider.",
        ) from exc

    except GroqClientError as exc:
        logger.error("LLM client communication failure", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="An error occurred communicating with the LLM provider.",
        ) from exc

    except GenerationError as exc:
        logger.error("RAG generation pipeline error", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate grounded answer from retrieved context.",
        ) from exc

    except Exception as exc:
        logger.error("Unexpected error in answer generation endpoint", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred during answer generation.",
        ) from exc


def _format_sse_event(event_name: str, payload: dict[str, Any]) -> str:
    """Format a single Server-Sent Event frame."""
    return f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"


def _map_stream_error(exc: Exception) -> tuple[str, str]:
    """Map domain exceptions to structured SSE error codes and safe user-facing messages."""
    if isinstance(exc, ValueError):
        return "invalid_request", str(exc)
    if isinstance(exc, ContextBudgetExceededError):
        return (
            "context_budget_exceeded",
            "The question or prompt is too large to fit within the model context budget.",
        )
    if isinstance(exc, GroqAuthError):
        return (
            "llm_auth_error",
            "LLM service currently unavailable. Please verify provider credentials.",
        )
    if isinstance(exc, GroqRateLimitError):
        return (
            "rate_limit_exceeded",
            "LLM provider rate limit exceeded. Please retry in a few moments.",
        )
    if isinstance(exc, GroqTimeoutError):
        return (
            "llm_timeout",
            "LLM provider timed out while generating the answer.",
        )
    if isinstance(exc, GroqModelUnavailableError):
        return (
            "model_unavailable",
            "The configured LLM model is currently unavailable on the provider.",
        )
    if isinstance(exc, GroqClientError):
        return (
            "llm_client_error",
            "An error occurred communicating with the LLM provider.",
        )
    if isinstance(exc, GenerationError):
        return (
            "generation_error",
            "Failed to generate grounded answer from retrieved context.",
        )
    return "internal_error", "An unexpected error occurred during answer generation."


@router.post(
    "/stream",
    status_code=status.HTTP_200_OK,
    summary="Stream grounded revision answer token-by-token via Server-Sent Events",
)
async def stream_answer(
    request: GenerationRequest,
    fastapi_request: Request,
    service: Any = Depends(get_generation_service),
    _: None = Depends(enforce_query_rate_limit),
) -> StreamingResponse:
    """Stream incremental answer tokens and final verified citations as SSE events."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
    cancel_event = threading.Event()

    def _run_stream_worker() -> None:
        stream_iter = None
        try:
            stream_iter = service.stream_answer(request)
            for item in stream_iter:
                if cancel_event.is_set():
                    break
                event_name = str(item.get("event", "token"))
                payload = item.get("data", {})
                loop.call_soon_threadsafe(queue.put_nowait, (event_name, payload))
        except Exception as exc:
            if not cancel_event.is_set():
                code, detail = _map_stream_error(exc)
                logger.error(
                    "Streaming answer generation error",
                    extra={"code": code, "error": str(exc)},
                )
                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    ("error", {"code": code, "detail": detail}),
                )
        finally:
            if stream_iter is not None and hasattr(stream_iter, "close"):
                try:
                    stream_iter.close()
                except Exception:
                    pass
            loop.call_soon_threadsafe(queue.put_nowait, None)

    worker_thread = threading.Thread(
        target=_run_stream_worker,
        name="lectra-sse-stream",
        daemon=True,
    )
    worker_thread.start()

    async def event_generator() -> AsyncGenerator[str, None]:
        try:
            while True:
                if await fastapi_request.is_disconnected():
                    logger.info("Client disconnected during answer stream; cancelling generator")
                    cancel_event.set()
                    break

                try:
                    item = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue

                if item is None:
                    break

                event_name, payload = item
                yield _format_sse_event(event_name, payload)
        except asyncio.CancelledError:
            cancel_event.set()
            raise
        finally:
            cancel_event.set()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
