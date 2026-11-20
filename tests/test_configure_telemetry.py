import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

SRC_DIR = Path(__file__).resolve().parents[1] / "src"

# configure_telemetry() installs global OpenTelemetry providers and HTTP client
# instrumentation that cannot be fully undone, so the check runs in a fresh
# interpreter and leaves the pytest process untouched.
SCRIPT = textwrap.dedent(
    """
    import io

    import fastapi
    from fastapi.testclient import TestClient
    from opentelemetry.sdk.metrics.export import ConsoleMetricExporter
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from boe_rag import observability

    # Keep the check offline and fast: OTLP exporters retry with backoff for
    # minutes against an unreachable collector during shutdown.
    spans = InMemorySpanExporter()
    observability.OTLPSpanExporter = lambda **_: spans
    observability.OTLPMetricExporter = lambda **_: ConsoleMetricExporter(out=io.StringIO())

    app = fastapi.FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    runtime = observability.configure_telemetry(app)
    assert runtime is not None, "configure_telemetry returned None"
    with TestClient(app) as client:
        assert client.get("/ping").json() == {"ok": True}
    # Leaving the TestClient context runs the shutdown handlers.
    assert runtime._closed, "shutdown handler was not registered"
    assert any("/ping" in span.name for span in spans.get_finished_spans())
    print("OK")
    """
)

# An app factory calls configure_telemetry() once per app; the second app used
# to get the cached runtime back without being instrumented.
SECOND_APP_SCRIPT = textwrap.dedent(
    """
    import io

    import fastapi
    from fastapi.testclient import TestClient
    from opentelemetry.sdk.metrics.export import ConsoleMetricExporter
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from boe_rag import observability

    spans = InMemorySpanExporter()
    observability.OTLPSpanExporter = lambda **_: spans
    observability.OTLPMetricExporter = lambda **_: ConsoleMetricExporter(out=io.StringIO())

    def make_app(path):
        app = fastapi.FastAPI()
        app.add_api_route(path, lambda: {"ok": True})
        return app

    first, second = make_app("/first"), make_app("/second")
    runtime = observability.configure_telemetry(first)
    assert observability.configure_telemetry(second) is runtime
    assert observability.configure_telemetry(second) is runtime  # idempotent
    TestClient(second).get("/second")
    runtime.tracer_provider.force_flush()
    names = [span.name for span in spans.get_finished_spans()]
    assert any("/second" in name for name in names), names
    runtime.shutdown()
    print("OK")
    """
)

# The default excluded URLs used to be bare words searched in
# "scheme://<Host header><path>": a host containing "docs" (a real deployment
# name, or a forged Host header) silenced every request.
EXCLUDED_URLS_SCRIPT = textwrap.dedent(
    """
    import io
    import os

    import fastapi
    from fastapi.testclient import TestClient
    from opentelemetry.sdk.metrics.export import ConsoleMetricExporter
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from boe_rag import observability

    os.environ.pop("OTEL_PYTHON_FASTAPI_EXCLUDED_URLS", None)
    spans = InMemorySpanExporter()
    observability.OTLPSpanExporter = lambda **_: spans
    observability.OTLPMetricExporter = lambda **_: ConsoleMetricExporter(out=io.StringIO())

    app = fastapi.FastAPI()
    for path in ("/query", "/healthz", "/health/live", "/health/ready", "/documents-health"):
        app.add_api_route(path, lambda: {"ok": True})
    runtime = observability.configure_telemetry(app)
    client = TestClient(app)

    def server_spans(path, host="api.example"):
        spans.clear()
        client.get(path, headers={"host": host})
        runtime.tracer_provider.force_flush()
        return [s.name for s in spans.get_finished_spans() if s.kind.name == "SERVER"]

    assert server_spans("/query") == ["GET /query"]
    assert server_spans("/query", host="docs.example.com") == ["GET /query"]
    assert server_spans("/query", host="metrics") == ["GET /query"]
    # Host and path reach the pattern as one string: with an open-ended
    # /health/.* a forged "Host: x/health" made /query read as /health/query.
    assert server_spans("/query", host="x/health") == ["GET /query"]
    assert server_spans("/query", host="x/docs") == ["GET /query"]
    assert server_spans("/documents-health") == ["GET /documents-health"]
    assert server_spans("/healthz") == []
    assert server_spans("/health/live") == []
    assert server_spans("/health/ready") == []
    runtime.shutdown()
    print("OK")
    """
)


# As in the instrumentation, the generic OTEL_PYTHON_EXCLUDED_URLS applies when
# the FastAPI-specific variable is not set; it used to be ignored.
GENERIC_EXCLUDED_URLS_SCRIPT = textwrap.dedent(
    """
    import io
    import os

    import fastapi
    from fastapi.testclient import TestClient
    from opentelemetry.sdk.metrics.export import ConsoleMetricExporter
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from boe_rag import observability

    os.environ.pop("OTEL_PYTHON_FASTAPI_EXCLUDED_URLS", None)
    os.environ["OTEL_PYTHON_EXCLUDED_URLS"] = "^[^:/]+://[^/]*/internal$"
    spans = InMemorySpanExporter()
    observability.OTLPSpanExporter = lambda **_: spans
    observability.OTLPMetricExporter = lambda **_: ConsoleMetricExporter(out=io.StringIO())

    app = fastapi.FastAPI()
    for path in ("/query", "/internal"):
        app.add_api_route(path, lambda: {"ok": True})
    runtime = observability.configure_telemetry(app)
    client = TestClient(app)

    def server_spans(path):
        spans.clear()
        client.get(path)
        runtime.tracer_provider.force_flush()
        return [s.name for s in spans.get_finished_spans() if s.kind.name == "SERVER"]

    assert server_spans("/internal") == []
    assert server_spans("/query") == ["GET /query"]
    # The FastAPI-specific variable still wins over the generic one.
    os.environ["OTEL_PYTHON_FASTAPI_EXCLUDED_URLS"] = ""
    assert observability._excluded_urls() == ""
    runtime.shutdown()
    print("OK")
    """
)


def _run(script: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(
        OTEL_SDK_DISABLED="false",
        PYTHONPATH=os.pathsep.join(filter(None, [str(SRC_DIR), env.get("PYTHONPATH")])),
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        # The callers report stdout/stderr; a CalledProcessError would not.
        check=False,
    )


def test_configure_telemetry_registers_shutdown_on_current_fastapi():
    result = _run(SCRIPT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("OK")


def test_configure_telemetry_instruments_every_app():
    result = _run(SECOND_APP_SCRIPT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("OK")


def test_default_excluded_urls_only_match_the_path():
    result = _run(EXCLUDED_URLS_SCRIPT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("OK")


def test_generic_excluded_urls_variable_is_honoured():
    result = _run(GENERIC_EXCLUDED_URLS_SCRIPT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("OK")


def test_compose_sets_the_same_excluded_urls_as_the_default():
    from boe_rag.observability import DEFAULT_EXCLUDED_URLS

    compose = (SRC_DIR.parent / "docker-compose.observability.yml").read_text(encoding="utf-8")
    # `$$` is Compose's escape for a literal `$`.
    escaped = DEFAULT_EXCLUDED_URLS.replace("$", "$$")
    assert f"OTEL_PYTHON_FASTAPI_EXCLUDED_URLS: '{escaped}'" in compose
