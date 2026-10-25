import pytest

from boe_rag.observability import _otlp_insecure


def test_unset_defers_to_exporter_scheme_detection(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_INSECURE", raising=False)
    assert _otlp_insecure() is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [("true", True), ("1", True), ("YES", True), ("false", False), ("0", False)],
)
def test_explicit_value_is_honoured(monkeypatch, value, expected):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_INSECURE", value)
    assert _otlp_insecure() is expected


def test_scheme_less_endpoint_uses_tls_by_default(monkeypatch):
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

    monkeypatch.delenv("OTEL_EXPORTER_OTLP_INSECURE", raising=False)
    exporter = OTLPSpanExporter(endpoint="collector.example.com:4317", insecure=_otlp_insecure())
    try:
        assert exporter._insecure is False
    finally:
        exporter.shutdown()
    plain = OTLPSpanExporter(endpoint="http://localhost:4317", insecure=_otlp_insecure())
    try:
        assert plain._insecure is True
    finally:
        plain.shutdown()
