# NetSight

Plataforma de monitoreo de red con detección de anomalías (AIOps). Recolecta métricas
SNMP, syslog y sondas de latencia y pérdida; las lleva por Redis Streams a TimescaleDB;
detecta en línea picos de tráfico, caídas intermitentes de enlace y degradación de
equipos; y lo muestra en un dashboard web en tiempo real. Todo corre en local con
`docker compose up` sobre dispositivos simulados que hablan protocolos reales.

**Estado:** Fases 0–3 terminadas (ingesta, API y dashboard, detección de anomalías). La
Fase 4 (alertas por Telegram y correo) está en plan. El avance, las decisiones y los
números de cada fase están en [`docs/PROGRESS.md`](docs/PROGRESS.md).

## Arquitectura

```mermaid
flowchart LR
    sim["Simulador<br/>SNMP, syslog, eco UDP"] --> agent["netsight-agent"]
    dev["Equipos reales"] --> agent
    agent -- "lotes de métricas" --> bus[("Redis Streams")]
    bus --> writer["writer"] --> db[("TimescaleDB")]
    bus --> detector["detector<br/>(z-score / STL / Isolation Forest)"]
    detector -- "anomalías" --> db
    detector -- "anomalies.v1" --> bus
    bus -. "Fase 4" .-> alerter["alerter<br/>Telegram, correo"]
    db --> api["FastAPI<br/>REST + WebSocket"]
    bus -- "en vivo" --> api
    api <--> ui["Dashboard React"]
```

El detector y el writer son grupos de consumidores independientes: una escritura lenta en
la base nunca retrasa una detección. El detalle está en
[`docs/architecture.md`](docs/architecture.md) y las decisiones en
[`docs/adr/`](docs/adr/README.md).

## Cómo correrlo en local

Requisitos: Docker con Compose v2 (Docker Desktop en Windows o macOS). No hace falta un
`.env`: cada valor tiene un default de desarrollo.

```sh
docker compose up -d --build --wait     # o: make up
```

La primera vez tarda unos minutos (construye las imágenes y entrena el modelo). Al
arrancar, el simulador genera dos días de historia para 10 dispositivos virtuales y el
detector se calienta con ella.

| Servicio | URL | Acceso |
|---|---|---|
| Dashboard | <http://localhost:8081> | `admin` / `netsight` |
| Grafana (monitoreo del propio sistema) | <http://localhost:3000> | `admin` / `netsight` |
| Prometheus | <http://localhost:9090> | — |
| API de control del simulador | <http://localhost:8091/devices> | — |

Estas credenciales son solo para desarrollo local; se cambian en `.env` (ver
[`.env.example`](.env.example)).

Para ver una detección, inyecta una falla y abre el dispositivo en el dashboard:

```sh
curl -X POST http://localhost:8091/faults -H "Content-Type: application/json" \
  -d '{"device": "core-rtr-01", "kind": "link_down", "interface": "Te0/0/2", "duration_s": 180}'
```

El detector abre la anomalía unos 17 s después del inicio de la falla. Los tipos de falla
son `link_down`, `flapping`, `saturation`, `packet_loss` y `degradation`.

Para apagar: `make down` (conserva los datos) o `make clean` (borra los volúmenes).

## Resultados medidos

| Qué | Resultado |
|---|---|
| F1 por evento, set sintético de prueba (semillas y parámetros distintos a los de entrenamiento) | z-score móvil **0.955** · Isolation Forest **0.870** (0.898 con el modelo entrenado en Linux que se despliega) · STL 0.833 |
| F1 por evento en [NAB](https://github.com/numenta/NAB) (benchmark externo) | z-score 0.333 · Isolation Forest 0.232 · STL 0.038 |
| Retraso de detección, test sintético (mediana / p95) | z-score 26 s / 2.1 min |
| Latencia de inferencia, un sondeo de un dispositivo (22 series) | p50 7.6 ms · p95 9.9 ms |
| Ingesta máxima sostenida (laptop, un writer) | ~1.5 millones de muestras/min, p95 0.74 s (el piso pedido era 50,000/min) |
| API del dashboard (p95) | 15–60 ms según la petición |
| Latencia de alerta p95 | pendiente (Fase 4; meta < 5 s) |

La métrica es **por evento** con una tolerancia de 300 s, no punto por punto
([ADR-0003](docs/adr/0003-event-level-evaluation-metric.md)). El protocolo, las
iteraciones de diseño y las limitaciones (incluido por qué el resultado en NAB es bajo)
están en [`docs/evaluation.md`](docs/evaluation.md); `make evaluate` reproduce todos los
números. Los benchmarks están en [`docs/benchmarks/`](docs/benchmarks/README.md).

## Stack

Python 3.12 (asyncio, pysnmp, FastAPI, SQLAlchemy 2, Alembic, Pydantic v2), Redis
Streams, PostgreSQL + TimescaleDB, scikit-learn / statsmodels, React + TypeScript + Vite
(TanStack Query, ECharts), Docker Compose, Prometheus + Grafana y GitHub Actions
(lint, tipos, pruebas con cobertura ≥ 70 %, prueba de integración con compose e imágenes
multi-arquitectura amd64 + arm64). El agente de borde corre también en Raspberry Pi.

## Desarrollo

Hace falta [uv](https://docs.astral.sh/uv/), GNU make y Node LTS.

```sh
make install            # dependencias de todos los paquetes y hooks de pre-commit
make check              # lint, tipos y pruebas de Python
make test-integration   # pruebas de punta a punta contra el stack de compose
make test-rules         # reglas de alerta de Prometheus (usa Docker)
make evaluate           # reproduce docs/evaluation.md (~8 min)
make help               # todos los comandos
```

```
collectors/   agente de borde y simulador de dispositivos
backend/      API, writer, detector y migraciones
ml/           datasets sintéticos, features, modelos y evaluación
frontend/     dashboard React
libs/common/  esquemas de mensajes, MessageBus y modelos sintéticos compartidos
deploy/       compose, Prometheus y Grafana
docs/         arquitectura, ADR, evaluación, benchmarks y bitácora
```

La documentación y los commits están en español; el código y sus comentarios, en inglés.

## Licencia

[MIT](LICENSE)
