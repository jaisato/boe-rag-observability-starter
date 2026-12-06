"""Static checks for the infra/ configs, which the Python tests do not exercise."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _top_level_keys(path: Path) -> set[str]:
    return set(re.findall(r"^([A-Za-z_]+):", path.read_text(encoding="utf-8"), flags=re.MULTILINE))


def test_tempo_config_matches_the_pinned_tempo_major():
    compose = (ROOT / "docker-compose.observability.yml").read_text(encoding="utf-8")
    assert re.search(r"image: grafana/tempo:3\.\d+\.\d+\n", compose)
    keys = _top_level_keys(ROOT / "infra" / "tempo" / "tempo.yaml")
    # Tempo 3.x exits on the 2.x blocks: "field ingester not found in type app.Config".
    assert not keys & {"ingester", "compactor"}
    assert {"backend_scheduler", "backend_worker"} <= keys


# Paths the noise filter must drop (same whole paths as DEFAULT_EXCLUDED_URLS in
# src/boe_rag/observability.py) and lookalikes it must keep.
_EXCLUDED_PATHS = [
    "/health", "/health/live", "/health/ready", "/healthz", "/ready", "/readyz",
    "/metrics", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json",
]
_KEPT_PATHS = ["/api/v1/query", "/health/live/x", "/documents-health", "/healthcheck", "/docsx"]


def test_collector_noise_filter_drops_the_same_paths_as_the_application():
    config = (ROOT / "infra" / "otel-collector" / "config.yaml").read_text(encoding="utf-8")
    block = config.split("  filter/noise:", 1)[1].split("\n\n", 1)[0]
    # OTTL string literals unescape "\\" to "\": "\\." in the file is the regex "\.".
    patterns = [p.replace("\\\\", "\\") for p in re.findall(r'IsMatch\([^,]+, "(.*?)"\)', block)]
    assert len(patterns) == 2  # http.route and url.path
    for pattern in patterns:
        # Before, only a bare /health matched: the API's real probes (/health/live
        # and /health/ready) reached Tempo and the span metrics.
        assert [p for p in _EXCLUDED_PATHS if not re.search(pattern, p)] == []
        assert [p for p in _KEPT_PATHS if re.search(pattern, p)] == []


def test_application_default_exclusions_cover_the_same_paths():
    import pytest

    observability = pytest.importorskip("boe_rag.observability")
    url = "http://api:8000{}"
    pattern = observability.DEFAULT_EXCLUDED_URLS
    assert [p for p in _EXCLUDED_PATHS if not re.search(pattern, url.format(p))] == []
    assert [p for p in _KEPT_PATHS if re.search(pattern, url.format(p))] == []
