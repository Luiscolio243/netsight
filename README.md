# NetSight

Plataforma de monitoreo de red con detección de anomalías (AIOps). Recolecta métricas
SNMP, syslog y sondas de latencia y pérdida; las lleva por Redis Streams a TimescaleDB;
detecta en línea picos de tráfico, caídas intermitentes de enlace y degradación de
equipos; avisa por Telegram y correo con una gráfica y contexto; y lo muestra en un
dashboard web en tiempo real. Todo corre en local con `docker compose up` sobre
dispositivos simulados que hablan protocolos reales.

**Estado:** Fases 0–4 terminadas (ingesta, API y dashboard, detección de anomalías,
alertas). Falta la Fase 6 (documentación final y guion del demo). El avance, las
decisiones y los números de cada fase están en [`docs/PROGRESS.md`](docs/PROGRESS.md).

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
    bus --> alerter["alerter<br/>reglas, deduplicación, cooldown"]
    alerter -- "avisos con gráfica" --> notify["Telegram, correo"]
    alerter -- "estado de alertas y avisos" --> db
    db --> api["FastAPI<br/>REST + WebSocket"]
    bus -- "en vivo" --> api
    api <--> ui["Dashboard React"]
```

El detector y el writer son grupos de consumidores independientes: una escritura lenta en
la base nunca retrasa una detección. El alerter guarda en la base el estado de cada
alerta y cada aviso, así que un reinicio no pierde ni repite avisos
([ADR-0014](docs/adr/0014-alerting-rules-dedup-outbox.md)). El detalle está en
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
| Correos de las alertas (Mailpit) | <http://localhost:8025> | — |
| Mensajes de Telegram (simulados) | <http://localhost:8091/telegram/messages> | — |
| API de control del simulador | <http://localhost:8091/devices> | — |

Estas credenciales son solo para desarrollo local; se cambian en `.env` (ver
[`.env.example`](.env.example)).

Para ver una detección, inyecta una falla y abre el dispositivo en el dashboard:

```sh
curl -X POST http://localhost:8091/faults -H "Content-Type: application/json" \
  -d '{"device": "core-rtr-01", "kind": "link_down", "interface": "Te0/0/2", "duration_s": 180}'
```

El detector abre la anomalía unos 17 s después del inicio de la falla y el alerter la
avisa al momento: el correo aparece en Mailpit, el mensaje con su gráfica en el Telegram
simulado y la alerta en la sección **Alertas** del dashboard, con el estado de entrega de
cada canal. Los tipos de falla son `link_down`, `flapping`, `saturation`, `packet_loss` y
`degradation`. Las reglas (qué severidad va a qué canal, cooldown) están en
[`deploy/alerts/rules.yaml`](deploy/alerts/rules.yaml).

Para recibir los avisos en un bot de Telegram real, crea un bot con @BotFather, copia
`.env.example` a `.env` y llena `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` y
`TELEGRAM_API_BASE=https://api.telegram.org`; luego `docker compose up -d alerter`. El
archivo `.env` nunca se sube al repo.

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
| Latencia de alerta (entrada de la muestra al bus → Telegram o el servidor de correo aceptan el aviso) | p50 0.20 s · **p95 0.24 s** (meta < 5 s); desde el inicio real de una caída de enlace hasta el aviso, p50 24 s |

La métrica es **por evento** con una tolerancia de 300 s, no punto por punto
([ADR-0003](docs/adr/0003-event-level-evaluation-metric.md)). El protocolo, las
iteraciones de diseño y las limitaciones (incluido por qué el resultado en NAB es bajo)
están en [`docs/evaluation.md`](docs/evaluation.md); `make evaluate` reproduce todos los
números. Los benchmarks están en [`docs/benchmarks/`](docs/benchmarks/README.md).

## Stack

Python 3.12 (asyncio, pysnmp, FastAPI, SQLAlchemy 2, Alembic, Pydantic v2), Redis
Streams, PostgreSQL + TimescaleDB, scikit-learn / statsmodels, matplotlib (gráficas de
los avisos), Mailpit, React + TypeScript + Vite
(TanStack Query, ECharts), Docker Compose, Prometheus + Grafana y GitHub Actions
(lint, tipos, pruebas con cobertura ≥ 70 %, prueba de integración con compose e imágenes
multi-arquitectura amd64 + arm64). El agente de borde corre también en Raspberry Pi.

## Desarrollo

Hace falta [uv](https://docs.astral.sh/uv/), GNU make y Node LTS.

```sh
make install            # dependencias de todos los paquetes y hooks de pre-commit
make check              # lint, tipos y pruebas de Python
make test-integration   # pruebas de punta a punta contra el stack de compose
make evaluate           # reproduce docs/evaluation.md (~8 min)
make bench-alerts       # latencia de alerta con 20 caídas de enlace (stack arriba, ~8 min)
make help               # todos los comandos
```

```
collectors/   agente de borde y simulador de dispositivos
backend/      API, writer, detector, alerter y migraciones
ml/           datasets sintéticos, features, modelos y evaluación
frontend/     dashboard React
libs/common/  esquemas de mensajes, MessageBus y modelos sintéticos compartidos
deploy/       compose, reglas de alertas, Prometheus y Grafana
docs/         arquitectura, ADR, evaluación, benchmarks y bitácora
```

La documentación y los commits están en español; el código y sus comentarios, en inglés.

## Licencia

[MIT](LICENSE)
