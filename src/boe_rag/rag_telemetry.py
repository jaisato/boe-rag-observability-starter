"""Low-cardinality business telemetry for the BOE legal RAG pipeline.

This module intentionally records *shape and outcome*, never query text,
prompts, retrieved passages, generated answers, document IDs or chunk IDs.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

_TRACER = trace.get_tracer("boe_rag.rag", "1.0.0")
_METER = metrics.get_meter("boe_rag.rag", "1.0.0")

_QUERY_REQUESTS = _METER.create_counter(
    "rag.query.requests",
    unit="1",
    description="Number of RAG query attempts.",
)
_QUERY_DURATION = _METER.create_histogram(
    "rag.query.duration",
    unit="s",
    description="End-to-end RAG query duration.",
)
_RETRIEVAL_DOCUMENTS = _METER.create_histogram(
    "rag.retrieval.documents",
    unit="1",
    description="Number of candidates returned by retrieval.",
)
_RETRIEVAL_TOP_SCORE = _METER.create_histogram(
    "rag.retrieval.top_score",
    unit="1",
    description="Top retrieval score after normalization.",
)
_ANSWER_EMPTY = _METER.create_counter(
    "rag.answer.empty",
    unit="1",
    description="Number of empty or whitespace-only answers.",
)
_LLM_TOKENS = _METER.create_counter(
    "rag.llm.tokens",
    unit="1",
    description="LLM input and output token usage.",
)
_FEEDBACK = _METER.create_counter(
    "rag.feedback",
    unit="1",
    description="Explicit positive or negative feedback.",
)

_ALLOWED_STAGES = {"retrieve", "rerank", "generate", "citations", "feedback"}


def _safe_label(value: str | None, fallback: str = "unknown") -> str:
    """Bound label size and character set; do not pass user-controlled values."""

    if not value:
        return fallback
    normalized = "".join(ch for ch in value.strip().lower() if ch.isalnum() or ch in "-_.:")
    return normalized[:80] or fallback


def _finite_float(value: float | None, default: float = 0.0) -> float:
    try:
        result = float(value) if value is not None else default
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _query_metric_attributes(
    *,
    vector_backend: str,
    reranker_enabled: bool,
) -> dict[str, Any]:
    return {
        "rag.corpus": "boe",
        "vector.backend": _safe_label(vector_backend),
        "rag.reranker.enabled": bool(reranker_enabled),
    }


@contextmanager
def observe_query(
    *,
    top_k: int,
    vector_backend: str = "pgvector",
    reranker_enabled: bool = True,
) -> Iterator[Span]:
    """Observe a complete /query operation and keep its labels bounded."""

    metric_attributes = _query_metric_attributes(
        vector_backend=vector_backend,
        reranker_enabled=reranker_enabled,
    )
    _QUERY_REQUESTS.add(1, metric_attributes)
    started = time.perf_counter()

    with _TRACER.start_as_current_span(
        "rag.query",
        kind=SpanKind.INTERNAL,
        record_exception=False,
        set_status_on_exception=False,
        attributes={
            **metric_attributes,
            "rag.stage": "query",
            "rag.retrieval.top_k": max(1, min(int(top_k), 100)),
        },
    ) as span:
        try:
            yield span
        except Exception as exc:
            # Type is actionable and low-cardinality; message/stack can contain
            # legal text, prompts or provider payloads and is not recorded here.
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
        finally:
            _QUERY_DURATION.record(time.perf_counter() - started, metric_attributes)


@contextmanager
def stage_span(stage: str, **attributes: Any) -> Iterator[Span]:
    """Create a bounded child span for a RAG stage."""

    normalized_stage = stage if stage in _ALLOWED_STAGES else "other"
    safe_attributes: dict[str, Any] = {"rag.stage": normalized_stage}
    for key, value in attributes.items():
        if key in {
            "vector.backend",
            "rag.reranker.enabled",
            "rag.retrieval.top_k",
            "db.system.name",
            "peer.service",
        }:
            safe_attributes[key] = value

    with _TRACER.start_as_current_span(
        f"rag.{normalized_stage}",
        kind=SpanKind.INTERNAL,
        record_exception=False,
        set_status_on_exception=False,
        attributes=safe_attributes,
    ) as span:
        try:
            yield span
        except Exception as exc:
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise


@contextmanager
def llm_span(*, provider: str, model: str) -> Iterator[Span]:
    """Trace an outbound LLM call without prompt or completion content."""

    safe_provider = _safe_label(provider)
    safe_model = _safe_label(model)
    attributes = {
        "rag.stage": "generate",
        "llm.provider": safe_provider,
        "llm.model": safe_model,
        "gen_ai.request.model": safe_model,
        "peer.service": f"llm:{safe_provider}",
    }
    with _TRACER.start_as_current_span(
        "rag.generate.llm",
        kind=SpanKind.CLIENT,
        record_exception=False,
        set_status_on_exception=False,
        attributes=attributes,
    ) as span:
        try:
            yield span
        except Exception as exc:
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise


def record_retrieval(
    span: Span,
    *,
    result_count: int,
    top_score: float | None,
    low_score_threshold: float,
    vector_backend: str,
) -> bool:
    """Record retrieval quality and return whether the result is low-score."""

    count = max(0, int(result_count))
    score = _finite_float(top_score)
    threshold = _finite_float(low_score_threshold)
    low_score = count == 0 or score < threshold
    metric_attributes = {
        "rag.corpus": "boe",
        "vector.backend": _safe_label(vector_backend),
    }

    _RETRIEVAL_DOCUMENTS.record(count, metric_attributes)
    if count > 0:
        _RETRIEVAL_TOP_SCORE.record(score, metric_attributes)

    span.set_attribute("rag.retrieval.result_count", count)
    span.set_attribute("rag.retrieval.top_score", score)
    span.set_attribute("rag.retrieval.low_score", low_score)
    return low_score


def record_answer(
    span: Span,
    *,
    answer: str | None,
    vector_backend: str,
    reranker_enabled: bool,
) -> bool:
    """Record answer presence and length, but never the answer content."""

    stripped = (answer or "").strip()
    empty = not stripped
    span.set_attribute("rag.answer.empty", empty)
    span.set_attribute("rag.answer.length_chars", len(stripped))
    if empty:
        _ANSWER_EMPTY.add(
            1,
            _query_metric_attributes(
                vector_backend=vector_backend,
                reranker_enabled=reranker_enabled,
            ),
        )
    return empty


def record_llm_usage(
    *,
    provider: str,
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
) -> None:
    """Record token counts using only controlled provider/model labels."""

    base: Mapping[str, Any] = {
        "rag.corpus": "boe",
        "llm.provider": _safe_label(provider),
        "llm.model": _safe_label(model),
    }
    if input_tokens is not None:
        _LLM_TOKENS.add(
            max(0, int(input_tokens)),
            {**base, "token.type": "input"},
        )
    if output_tokens is not None:
        _LLM_TOKENS.add(
            max(0, int(output_tokens)),
            {**base, "token.type": "output"},
        )


_POSITIVE_FEEDBACK = frozenset({"positive", "up", "1", "true"})
_NEGATIVE_FEEDBACK = frozenset({"negative", "down", "0", "false"})


def record_feedback(value: str | bool | int | None) -> None:
    """Record controlled feedback values and force negative feedback traces in.

    Anything that is not a known positive or negative value is ``unknown``.
    Before, every other value counted as negative (and forced its trace into
    Tempo): a padded or capitalised ``"Positive "``, an empty string or a
    ``"neutral"`` from the UI inflated the negative-feedback rate, and ``None``
    raised AttributeError in the request handler. A thumbs-down sent as
    ``False`` or ``0`` is negative, like ``"false"`` and ``"0"``: only ``None``
    stands for "no value".
    """

    token = "" if value is None else str(value).strip().lower()
    if token in _POSITIVE_FEEDBACK:
        normalized = "positive"
    elif token in _NEGATIVE_FEEDBACK:
        normalized = "negative"
    else:
        normalized = "unknown"
    _FEEDBACK.add(1, {"rag.corpus": "boe", "rag.feedback": normalized})
    current_span = trace.get_current_span()
    if current_span.is_recording():
        current_span.set_attribute("rag.feedback", normalized)


def mark_force_sample(reason: str = "manual") -> None:
    """Ask the Collector to retain the current trace; reason is bounded."""

    current_span = trace.get_current_span()
    if current_span.is_recording():
        current_span.set_attribute("app.force_sample", True)
        current_span.set_attribute("app.force_sample.reason", _safe_label(reason))
