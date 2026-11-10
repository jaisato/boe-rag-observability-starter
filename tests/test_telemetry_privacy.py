import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from boe_rag import rag_telemetry as telemetry


@pytest.mark.parametrize("kind", ["query", "stage", "llm"])
def test_error_message_and_stack_never_enter_exported_spans(monkeypatch, kind):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "_TRACER", provider.get_tracer("privacy-test"))
    contexts = {
        "query": lambda: telemetry.observe_query(top_k=5),
        "stage": lambda: telemetry.stage_span("retrieve"),
        "llm": lambda: telemetry.llm_span(provider="fake", model="test"),
    }
    try:
        with pytest.raises(RuntimeError), contexts[kind]():
            raise RuntimeError("CONFIDENTIAL_PROMPT_SENTINEL")
        [span] = exporter.get_finished_spans()
        assert span.attributes["error.type"] == "RuntimeError"
        assert span.status.description == "RuntimeError"
        assert not span.events
        assert "CONFIDENTIAL_PROMPT_SENTINEL" not in span.to_json()
    finally:
        provider.shutdown()


def test_api_integration_example_executes_without_undefined_service(monkeypatch):
    import importlib.util
    from dataclasses import dataclass
    from pathlib import Path

    from fastapi.testclient import TestClient

    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    example_path = Path(__file__).resolve().parents[1] / "examples" / "api_integration.py"
    spec = importlib.util.spec_from_file_location("api_integration", example_path)
    assert spec is not None and spec.loader is not None
    api_integration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api_integration)

    @dataclass
    class Hit:
        score: float = 0.91

    @dataclass
    class Gen:
        answer: str = "Respuesta citada [1]"
        input_tokens: int = 12
        output_tokens: int = 8

    class StubRAGService:
        vector_backend = "qdrant"
        reranker_enabled = True
        llm_provider = "ollama"
        llm_model = "qwen3:8b"
        low_score_threshold = 0.5

        async def retrieve(self, query: str, top_k: int):
            return [Hit()]

        async def rerank(self, query: str, hits):
            return hits

        async def generate(self, query: str, hits):
            return Gen()

    api_integration.app.dependency_overrides[api_integration.get_rag_service] = StubRAGService
    try:
        with TestClient(api_integration.app) as client:
            resp = client.post("/query", json={"query": "artículo 14 CE", "top_k": 3})
        assert resp.status_code == 200
        assert resp.json()["answer"] == "Respuesta citada [1]"
    finally:
        api_integration.app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("up", "positive"),
        (" Positive ", "positive"),
        ("TRUE", "positive"),
        ("down", "negative"),
        ("Negative\n", "negative"),
        ("0", "negative"),
        # A boolean or integer thumbs up/down: `value or ""` turned False and 0
        # into "unknown" while True and 1 stayed positive.
        (True, "positive"),
        (1, "positive"),
        (False, "negative"),
        (0, "negative"),
        ("neutral", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_feedback_only_counts_explicit_values(monkeypatch, value, expected):
    recorded = []

    class FakeCounter:
        def add(self, amount, attributes):
            recorded.append(attributes["rag.feedback"])

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "_FEEDBACK", FakeCounter())
    try:
        with provider.get_tracer("feedback-test").start_as_current_span("rag.feedback"):
            telemetry.record_feedback(value)
        assert recorded == [expected]
        [span] = exporter.get_finished_spans()
        assert span.attributes["rag.feedback"] == expected
    finally:
        provider.shutdown()
