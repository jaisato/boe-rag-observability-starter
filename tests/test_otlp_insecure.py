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


@pytest.mark.parametrize("signal", ["traces", "metrics"])
def test_signal_specific_variable_wins_over_generic(monkeypatch, signal):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_INSECURE", "true")
    monkeypatch.setenv(f"OTEL_EXPORTER_OTLP_{signal.upper()}_INSECURE", "false")
    assert _otlp_insecure(signal) is False
    assert _otlp_insecure() is True


def test_signal_specific_variable_alone_is_honoured(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_INSECURE", raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_INSECURE", "true")
    assert _otlp_insecure("traces") is True
    assert _otlp_insecure("metrics") is None


@pytest.mark.parametrize(("value", "expected"), [("5000", 5000), ("abc", 15000), ("0", 15000), ("-1", 15000)])
def test_metric_export_interval_falls_back_on_bad_values(monkeypatch, value, expected):
    from boe_rag.observability import _env_positive_int

    monkeypatch.setenv("OTEL_METRIC_EXPORT_INTERVAL", value)
    assert _env_positive_int("OTEL_METRIC_EXPORT_INTERVAL", 15000) == expected
