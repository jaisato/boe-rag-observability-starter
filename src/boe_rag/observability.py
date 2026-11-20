"""OpenTelemetry bootstrap for the BOE legal RAG FastAPI service.

The application sends traces and metrics over OTLP/gRPC to the Collector.  The
SDK deliberately uses ALWAYS_ON head sampling: the Collector makes the actual
storage decision after the trace finishes (tail sampling).
"""

from __future__ import annotations

import atexit
import os
import socket
from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING, Any

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import (
    ExplicitBucketHistogramAggregation,
    View,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

if TYPE_CHECKING:
    from fastapi import FastAPI


@dataclass
class TelemetryRuntime:
    """Owns SDK providers and shuts them down exactly once."""

    tracer_provider: TracerProvider
    meter_provider: MeterProvider
    _closed: bool = False
    _lock: Lock = field(default_factory=Lock)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            # Flush traces before shutting down the metric reader/exporter.
            self.tracer_provider.force_flush(timeout_millis=5_000)
            self.meter_provider.force_flush(timeout_millis=5_000)
            self.tracer_provider.shutdown()
            self.meter_provider.shutdown()
            self._closed = True


_RUNTIME: TelemetryRuntime | None = None


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _otlp_insecure(signal: str | None = None) -> bool | None:
    """Explicit OTLP ``insecure`` setting for ``signal``, or ``None`` when unset.

    ``None`` lets the OTLP exporter decide from the endpoint scheme: plaintext
    only for ``http://`` and TLS otherwise. Forcing ``True`` here downgraded a
    scheme-less endpoint (``collector.example.com:4317``) to an unencrypted
    channel even though the exporter would have used TLS.

    As in the OTel spec, the signal-specific variable
    (``OTEL_EXPORTER_OTLP_TRACES_INSECURE`` / ``..._METRICS_INSECURE``) wins over
    the generic one. Before, only the generic variable was read and passed
    explicitly, which silently overrode a signal-specific value.
    """

    names = []
    if signal:
        names.append(f"OTEL_EXPORTER_OTLP_{signal.upper()}_INSECURE")
    names.append("OTEL_EXPORTER_OTLP_INSECURE")
    for name in names:
        if os.getenv(name) is not None:
            return _env_bool(name, False)
    return None


def _env_positive_int(name: str, default: int) -> int:
    """Positive integer from ``name``; a malformed value falls back to ``default``.

    ``int(os.getenv(...))`` raised ValueError and aborted application startup
    because of a typo in an observability setting.
    """

    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


def _first_env(*names: str, default: str) -> str:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return default


def configure_telemetry(app: FastAPI) -> TelemetryRuntime | None:
    """Configure OTel once and instrument FastAPI plus outbound HTTP clients.

    Call this immediately after constructing the FastAPI application and before
    serving requests. Returns ``None`` when ``OTEL_SDK_DISABLED=true``.
    """

    global _RUNTIME

    if _env_bool("OTEL_SDK_DISABLED", False):
        return None
    if _RUNTIME is not None:
        # Providers are process-global and set once, but each FastAPI app must be
        # instrumented: an app factory (or a second app in the same process) used
        # to get the runtime back with no server spans at all.
        _instrument_fastapi(app, _RUNTIME.tracer_provider, _RUNTIME.meter_provider)
        return _RUNTIME

    service_name = os.getenv("OTEL_SERVICE_NAME", "boe-rag-api")
    service_namespace = os.getenv("OTEL_SERVICE_NAMESPACE", "boe-rag")
    service_version = os.getenv("OTEL_SERVICE_VERSION", "dev")
    environment = os.getenv("DEPLOYMENT_ENV", "dev")
    instance_id = os.getenv("OTEL_SERVICE_INSTANCE_ID", socket.gethostname())

    common_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
    traces_endpoint = _first_env(
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        default=common_endpoint,
    )
    metrics_endpoint = _first_env(
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
        default=common_endpoint,
    )
    export_interval_ms = _env_positive_int("OTEL_METRIC_EXPORT_INTERVAL", 15_000)

    resource = Resource.create(
        {
            "service.name": service_name,
            "service.namespace": service_namespace,
            "service.version": service_version,
            "service.instance.id": instance_id,
            "deployment.environment.name": environment,
            "rag.corpus": "boe",
        }
    )

    tracer_provider = TracerProvider(resource=resource, sampler=ALWAYS_ON)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(endpoint=traces_endpoint, insecure=_otlp_insecure("traces")),
            max_queue_size=2_048,
            max_export_batch_size=512,
            schedule_delay_millis=2_000,
            export_timeout_millis=10_000,
        )
    )
    trace.set_tracer_provider(tracer_provider)

    metric_reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=metrics_endpoint, insecure=_otlp_insecure("metrics")),
        export_interval_millis=export_interval_ms,
        export_timeout_millis=10_000,
    )
    metric_views = [
        View(
            instrument_name="rag.query.duration",
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=(0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 10, 20, 30, 60)
            ),
        ),
        View(
            instrument_name="rag.retrieval.documents",
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=(0, 1, 2, 3, 5, 8, 10, 20, 50)
            ),
        ),
        View(
            instrument_name="rag.retrieval.top_score",
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=(0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)
            ),
        ),
    ]
    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[metric_reader],
        views=metric_views,
    )
    metrics.set_meter_provider(meter_provider)

    _instrument_fastapi(app, tracer_provider, meter_provider)
    _instrument_http_clients(tracer_provider)

    runtime = TelemetryRuntime(
        tracer_provider=tracer_provider,
        meter_provider=meter_provider,
    )
    _RUNTIME = runtime
    # Starlette 1.x removed ``Starlette.add_event_handler``; recent FastAPI only
    # keeps it on the router. Calling it on the app raised AttributeError at
    # startup, so resolve whichever is available (atexit remains the fallback).
    add_handler = getattr(app, "add_event_handler", None) or getattr(
        getattr(app, "router", None), "add_event_handler", None
    )
    if add_handler is not None:
        add_handler("shutdown", runtime.shutdown)
    atexit.register(runtime.shutdown)
    return runtime


# Routes that get no server span by default (comma-separated regexes, as in
# OTEL_PYTHON_FASTAPI_EXCLUDED_URLS). The instrumentation runs ``re.search``
# against ``scheme://<Host header><path>``, so the old unanchored list
# ("health,...,docs,...") also matched the *host*: a service reached as
# docs.example.com, or any client sending a forged ``Host: docs``, produced no
# server spans at all (and no trace-derived RED metrics), and it matched paths
# such as /documents-health. The pattern is anchored at both ends and lists
# whole paths. Host and path arrive as one string, so an open-ended
# ``/health/.*`` still let a forged ``Host: x/health`` hide any route
# (``http://x/health`` + ``/query`` reads as the path /health/query; uvicorn
# accepts that header). The only sub-paths kept out are the known ones:
# /health/live, /health/ready and /docs/oauth2-redirect.
DEFAULT_EXCLUDED_URLS = (
    r"^[^:/]+://[^/]*/(?:health(?:/(?:live|ready))?|healthz|ready|readyz|metrics"
    r"|docs(?:/oauth2-redirect)?|redoc|openapi\.json)$"
)


def _instrument_fastapi(
    app: FastAPI,
    tracer_provider: TracerProvider,
    meter_provider: MeterProvider,
) -> None:
    if getattr(app, "_is_instrumented_by_opentelemetry", False):
        return
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=tracer_provider,
        meter_provider=meter_provider,
        excluded_urls=_excluded_urls(),
    )


def _excluded_urls() -> str:
    """Excluded URLs as the instrumentation itself would resolve them.

    The FastAPI-specific ``OTEL_PYTHON_FASTAPI_EXCLUDED_URLS`` wins, then the
    generic ``OTEL_PYTHON_EXCLUDED_URLS`` that every Python instrumentation
    honours, then ``DEFAULT_EXCLUDED_URLS``. The value is passed explicitly, so
    before only the specific variable was read and the generic one was silently
    ignored for server spans.
    """

    for name in ("OTEL_PYTHON_FASTAPI_EXCLUDED_URLS", "OTEL_PYTHON_EXCLUDED_URLS"):
        value = os.getenv(name)
        if value is not None:
            return value
    return DEFAULT_EXCLUDED_URLS


def _instrument_http_clients(tracer_provider: TracerProvider) -> None:
    """Instrument httpx/requests only when the client library is installed.

    ``opentelemetry.instrumentation.requests`` imports ``requests`` at module
    import time, so a top-level import made this whole module unusable in
    services that only depend on httpx (ModuleNotFoundError at startup).
    """

    try:
        import httpx  # noqa: F401
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    except ImportError:
        pass
    else:
        HTTPXClientInstrumentor().instrument(tracer_provider=tracer_provider)

    try:
        import requests  # noqa: F401
        from opentelemetry.instrumentation.requests import RequestsInstrumentor
    except ImportError:
        pass
    else:
        RequestsInstrumentor().instrument(tracer_provider=tracer_provider)


def instrument_sqlalchemy(engine: Any) -> None:
    """Instrument an existing SQLAlchemy engine used by pgvector.

    Keep SQL text capture disabled. The Collector also deletes ``db.statement``
    and ``db.query.text`` as a second line of defence.
    """

    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    SQLAlchemyInstrumentor().instrument(
        engine=engine,
        tracer_provider=trace.get_tracer_provider(),
        enable_commenter=False,
    )


def instrument_psycopg() -> None:
    """Instrument psycopg globally when the project does not use SQLAlchemy."""

    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

    PsycopgInstrumentor().instrument(
        tracer_provider=trace.get_tracer_provider(),
        enable_commenter=False,
    )
