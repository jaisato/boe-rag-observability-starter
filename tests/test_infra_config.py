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
