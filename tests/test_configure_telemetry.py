import pytest

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from boe_rag import observability  # noqa: E402


def test_configure_telemetry_registers_shutdown_on_current_fastapi(monkeypatch):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "1")
    monkeypatch.setattr(observability, "_RUNTIME", None)
    app = fastapi.FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    runtime = observability.configure_telemetry(app)
    assert runtime is not None
    try:
        with TestClient(app) as client:
            assert client.get("/ping").json() == {"ok": True}
        # Leaving the TestClient context runs the shutdown handlers.
        assert runtime._closed
    finally:
        runtime.shutdown()
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.uninstrument_app(app)
