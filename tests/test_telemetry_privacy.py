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
        with pytest.raises(RuntimeError):
            with contexts[kind]():
                raise RuntimeError("CONFIDENTIAL_PROMPT_SENTINEL")
        [span] = exporter.get_finished_spans()
        assert span.attributes["error.type"] == "RuntimeError"
        assert span.status.description == "RuntimeError"
        assert not span.events
        assert "CONFIDENTIAL_PROMPT_SENTINEL" not in span.to_json()
    finally:
        provider.shutdown()
