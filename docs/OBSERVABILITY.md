# Guía de puesta en marcha: BOE Legal RAG

## 1. Qué se observa

### Señales técnicas

- Peticiones FastAPI y propagación de contexto.
- Llamadas HTTP salientes al proveedor LLM.
- Consultas a PostgreSQL/pgvector o Qdrant.
- Errores y duración de cada span.
- Estado interno del Collector, Tempo y Prometheus.

### Señales de negocio RAG

- Consultas por segundo y duración end-to-end.
- Etapas `retrieve`, `rerank`, `generate` y `citations`.
- Cantidad de candidatos recuperados y score top-1.
- Respuestas vacías.
- Tokens de entrada/salida por proveedor y modelo.
- Feedback positivo/negativo (`up`/`positive`/`true`/`1` y `down`/`negative`/`false`/`0`,
  sin distinguir mayúsculas ni espacios); cualquier otro valor cuenta como `unknown`
  y no fuerza la traza.

No se registran preguntas, prompts, fragmentos del BOE, respuestas, IDs de chunk,
IDs de usuario, cabeceras de autenticación ni sentencias SQL.

## 2. Flujo del Collector

```text
OTLP receiver
   ├─► resource + privacy + noise filter
   │      ├─► span_metrics ─┐
   │      └─► service_graph ├─► metrics pipeline ─► Prometheus exporter :8889
   │                        ┘
   └─► resource + privacy + noise filter
          └─► tail_sampling ─► batch ─► Tempo OTLP :4317
```

Separar ambos pipelines evita sesgar las métricas RED. El 100% de los spans
alimenta Prometheus; solo las trazas seleccionadas ocupan almacenamiento en Tempo.

## 3. Integración Python

Instala las dependencias junto con las del proyecto:

```bash
pip install -r requirements-observability.txt
```

En `src/boe_rag/api/main.py` —o el módulo equivalente— llama a
`configure_telemetry(app)` una sola vez, justo después de construir FastAPI.

```python
from fastapi import FastAPI
from boe_rag.observability import configure_telemetry

app = FastAPI(title="BOE Legal RAG")
configure_telemetry(app)
```

Para pgvector con SQLAlchemy, después de crear el engine:

```python
from boe_rag.observability import instrument_sqlalchemy

engine = create_engine(settings.database_url)
instrument_sqlalchemy(engine)
```

Para psycopg directo:

```python
from boe_rag.observability import instrument_psycopg

instrument_psycopg()
```

`examples/api_integration.py` muestra la colocación recomendada de spans y
métricas. Adapta únicamente las llamadas al servicio RAG y los nombres de campos.

### Regla de privacidad

No añadas a spans, métricas ni logs estos valores:

- `payload.query` o cualquier versión normalizada de la consulta.
- Prompt de sistema, mensajes o completion.
- Texto recuperado, answer, citas completas o contenido OCR.
- `chunk_id`, `document_id`, número de expediente, email, usuario o sesión.

Registra solo cantidades, booleanos, duraciones, scores y etiquetas controladas.

## 4. Integración Docker

La plantilla presupone que el servicio FastAPI del Compose base se llama `api`.
Si se llama `app`, `backend` o similar, cambia solo la clave superior:

```yaml
services:
  backend:  # antes: api
    environment:
      OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4317
```

El resto de servicios se resuelve por DNS interno de Compose:

- API → `otel-collector:4317`
- Collector → `tempo:4317`
- Prometheus → `otel-collector:8889` y `otel-collector:8888`
- Grafana → `prometheus:9090` y `tempo:3200`

No configures `localhost` entre contenedores.

## 5. Validación previa

Copia el fichero de entorno y cambia la contraseña de Grafana:

```bash
cp .env.observability.example .env.observability
```

Valida la combinación de Compose:

```bash
docker compose \
  --env-file .env.observability \
  -f docker-compose.yml \
  -f docker-compose.observability.yml \
  config > /tmp/boe-rag.compose.yml
```

Valida el Collector con la misma imagen que se ejecutará:

```bash
docker run --rm \
  -e DEPLOYMENT_ENV=dev \
  -v "$PWD/infra/otel-collector/config.yaml:/etc/otelcol-contrib/config.yaml:ro" \
  otel/opentelemetry-collector-contrib:0.154.0 \
  validate --config=/etc/otelcol-contrib/config.yaml
```

Valida Prometheus y sus reglas:

```bash
docker run --rm --entrypoint=promtool \
  -v "$PWD/infra/prometheus:/etc/prometheus:ro" \
  prom/prometheus:v3.12.0 \
  check config /etc/prometheus/prometheus.yml

docker run --rm --entrypoint=promtool \
  -v "$PWD/infra/prometheus:/etc/prometheus:ro" \
  prom/prometheus:v3.12.0 \
  check rules /etc/prometheus/alerts.yml
```

Valida Tempo con la misma imagen (termina con error si el fichero tiene claves que
esa versión no reconoce, como los bloques `ingester` y `compactor` de Tempo 2.x):

```bash
docker run --rm \
  -v "$PWD/infra/tempo/tempo.yaml:/etc/tempo/tempo.yaml:ro" \
  grafana/tempo:3.0.0 \
  -config.file=/etc/tempo/tempo.yaml -config.verify=true -target=all
```

## 6. Arranque y parada

```bash
export COMPOSE="docker compose --env-file .env.observability -f docker-compose.yml -f docker-compose.observability.yml"
$COMPOSE pull
$COMPOSE up -d --build
$COMPOSE ps
$COMPOSE logs -f otel-collector
```

En shells donde no quieras usar una variable con espacios, repite los argumentos
`--env-file` y `-f` directamente.

Parada conservando datos:

```bash
$COMPOSE down
```

Parada eliminando Tempo, Prometheus y Grafana locales:

```bash
$COMPOSE down -v
```

## 7. Prueba funcional

Adapta el JSON al contrato real del endpoint:

```bash
curl -sS -X POST http://localhost:8000/query \
  -H 'content-type: application/json' \
  -d '{
    "query": "¿Qué plazo de recurso establece esta disposición?",
    "top_k": 8
  }'
```

Comprueba los componentes:

```text
API docs             http://localhost:8000/docs
Collector health     http://localhost:13133/
Collector internal   http://localhost:8888/metrics
OTLP-derived metrics http://localhost:8889/metrics
Tempo readiness      http://localhost:3200/ready
Prometheus targets   http://localhost:9090/targets
Grafana               http://localhost:3001
```

Las métricas de aplicación se exportan cada 15 segundos. El conector de métricas
de spans también vacía cada 15 segundos; espera al menos un ciclo antes de concluir
que falta telemetría.

## 8. Visualización en Grafana

### Dashboard provisionado

Entra con las credenciales de `.env.observability` y abre:

```text
Dashboards → BOE RAG → BOE RAG · Overview
```

Incluye:

- QPS, p95 y porcentaje de respuestas vacías.
- Scores y documentos recuperados.
- Tokens por proveedor/modelo/tipo.
- RED metrics por operación.
- Salud del Collector y expulsiones prematuras del tail sampler.
- Tráfico entre nodos del service graph.

### Trazas con TraceQL

Abre `Explore`, selecciona `Tempo` y prueba:

```traceql
{ resource.service.name = "boe-rag-api" }
```

Errores:

```traceql
{ resource.service.name = "boe-rag-api" && status = error }
```

Consultas lentas:

```traceql
{ resource.service.name = "boe-rag-api" && trace:duration > 3s }
```

Retrieval débil:

```traceql
{ resource.service.name = "boe-rag-api" && span.rag.retrieval.low_score = true }
```

Respuestas vacías:

```traceql
{ resource.service.name = "boe-rag-api" && span.rag.answer.empty = true }
```

Selecciona una traza para ver la cascada:

```text
POST /query
  └─ rag.query
       ├─ rag.retrieve
       │    └─ PostgreSQL/pgvector o Qdrant
       ├─ rag.rerank
       └─ rag.generate.llm
```

### Service Graph

En `Explore → Tempo`, abre la vista `Service Graph`. Grafana usa las métricas de
Prometheus generadas por `service_graph/boe`. Los atributos `peer.service` y
`db.*` permiten dibujar nodos virtuales aunque el proveedor LLM o la base de datos
no estén instrumentados.

### Métricas y exemplars

En un panel de latencia, activa exemplars o abre un punto que tenga `trace_id`.
Grafana saltará de la serie de Prometheus a la traza correspondiente en Tempo.

## 9. Consultas PromQL útiles

QPS:

```promql
sum(rate(rag_query_requests_total{service_name="boe-rag-api"}[5m]))
```

P95 end-to-end:

```promql
histogram_quantile(
  0.95,
  sum by (le) (
    rate(rag_query_duration_seconds_bucket{service_name="boe-rag-api"}[5m])
  )
)
```

Respuestas vacías:

```promql
100 *
sum(rate(rag_answer_empty_total{service_name="boe-rag-api"}[15m]))
/
clamp_min(sum(rate(rag_query_requests_total{service_name="boe-rag-api"}[15m])), 0.000001)
```

RED por span:

```promql
sum by (span_name, status_code) (
  rate(traces_span_metrics_calls_total{service_name="boe-rag-api"}[5m])
)
```

P95 por etapa:

```promql
histogram_quantile(
  0.95,
  sum by (le, span_name) (
    rate(traces_span_metrics_duration_seconds_bucket{service_name="boe-rag-api"}[5m])
  )
)
```

Tokens:

```promql
sum by (llm_provider, llm_model, token_type) (
  rate(rag_llm_tokens_total{service_name="boe-rag-api"}[5m])
)
```

## 10. Política de muestreo

Las políticas son OR:

| Caso | Conservación en Tempo |
|---|---:|
| Status OTel `ERROR` | 100% |
| Duración de traza ≥ 3 s | 100% |
| `rag.answer.empty=true` | 100% |
| `rag.retrieval.low_score=true` | 100% |
| `rag.feedback=negative` | 100% |
| `app.force_sample=true` | 100% |
| Tráfico normal | 10% |

El SDK usa `always_on`. Cambiarlo a un muestreo probabilístico en FastAPI haría
imposible que el Collector recuperase una traza descartada al principio, incluso
si termina lenta o con error.

## 11. Ajuste de capacidad

La configuración inicial está pensada para desarrollo o un despliegue pequeño:

- Collector: límite Docker de 512 MiB; `memory_limiter` a 400 MiB.
- Tail sampler: hasta 5.000 trazas en memoria y expectativa de 25 nuevas/s.
- Una traza individual se corta a 5 MiB.
- Tempo local retiene 7 días.
- Prometheus retiene 15 días.

Vigila:

```promql
sum(rate(otelcol_processor_tail_sampling_sampling_trace_dropped_too_early[5m]))
sum(rate(otelcol_exporter_send_failed_spans[5m]))
```

Si la primera crece, aumenta `num_traces` y memoria, reduce `decision_wait` o baja
el volumen. Para producción con varios Collectors, coloca una capa de enrutamiento
por `trace_id`: el tail sampler y el service graph necesitan todos los spans de
una traza en la misma instancia.

## 12. Solución de problemas

### Prometheus no muestra métricas RAG

1. Comprueba `http://localhost:9090/targets`.
2. Abre `http://localhost:8889/metrics` y busca `rag_query_requests`.
3. Revisa que `configure_telemetry(app)` se ejecute antes de servir.
4. Confirma `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317` dentro del contenedor.
5. Espera un ciclo de exportación de 15 segundos.

### Hay métricas, pero no trazas

1. Genera un error o una consulta de más de 3 segundos para forzar conservación.
2. Busca todas las trazas con `{ resource.service.name = "boe-rag-api" }`.
3. Revisa `docker compose ... logs tempo otel-collector`.
4. Comprueba el contador de fallos de exportación del Collector.

### El service graph está vacío

1. Genera varias consultas.
2. Confirma que existe `traces_service_graph_request_total` en Prometheus.
3. Añade `peer.service` a la llamada LLM y atributos `db.*` al acceso vectorial.
4. Asegura que todos los spans de la traza llegan al mismo Collector.

### Aparecen datos sensibles

Detén la exportación, elimina los bloques locales de Tempo si procede y revisa:

- Instrumentación manual que añada prompt/query/content.
- Instrumentación automática del proveedor LLM configurada para capturar contenido.
- Logs correlacionados que incluyan bodies.
- Nuevas claves no cubiertas por `attributes/privacy` y `transform/privacy_events`.

La defensa principal debe estar en la aplicación; el Collector es una segunda barrera.
