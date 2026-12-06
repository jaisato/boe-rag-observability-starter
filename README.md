# BOE Legal RAG · observabilidad con OpenTelemetry

Plantilla para añadir trazas, métricas y tail sampling al proyecto BOE-RAG sin
capturar preguntas, prompts, contexto recuperado ni respuestas.

## Arquitectura

```text
FastAPI BOE-RAG
  └─ OTLP/gRPC ─► OTel Collector
                   ├─ flujo completo ─► span_metrics + service_graph ─► Prometheus
                   └─ tail sampling ─► Tempo

Grafana ─► Prometheus (métricas, alertas, exemplars)
        └► Tempo (trazas, TraceQL, service graph)
```

Las métricas se derivan **antes** del muestreo. Tempo conserva todos los errores,
consultas de más de 3 segundos, respuestas vacías, retrieval con score bajo,
feedback negativo y el 10% del tráfico normal.

## Integración rápida

1. Copia el contenido de este directorio a la raíz del BOE-RAG.
2. Añade `requirements-observability.txt` a las dependencias de la imagen API.
3. Copia `src/boe_rag/observability.py` y `src/boe_rag/rag_telemetry.py` dentro del paquete.
4. En el módulo que crea FastAPI:

   ```python
   from fastapi import FastAPI
   from boe_rag.observability import configure_telemetry

   app = FastAPI()
   configure_telemetry(app)
   ```

5. Coloca los context managers y registradores de `examples/api_integration.py`
   alrededor de retrieval, reranking y generación.
6. Si el servicio del Compose base no se llama `api`, renombra la clave `api:`
   de `docker-compose.observability.yml`.
7. Copia el entorno:

   ```bash
   cp .env.observability.example .env.observability
   ```

## Arranque

```bash
docker compose \
  --env-file .env.observability \
  -f docker-compose.yml \
  -f docker-compose.observability.yml \
  config > /tmp/boe-rag.compose.yml

docker compose \
  --env-file .env.observability \
  -f docker-compose.yml \
  -f docker-compose.observability.yml \
  up -d --build
```

Abre:

- Grafana: `http://localhost:3001`
- Prometheus: `http://localhost:9090`
- API: `http://localhost:8000/docs`

El dashboard se provisiona en **Dashboards → BOE RAG → BOE RAG · Overview**.
Para trazas usa **Explore → Tempo**; para el grafo, **Explore → Tempo → Service Graph**.

La guía completa está en `docs/OBSERVABILITY.md`.

## Licencia

[MIT](LICENSE).
