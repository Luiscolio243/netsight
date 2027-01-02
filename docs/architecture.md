# NetSight — Arquitectura

> **Estado: aceptada (Fase 0, 2026-12-18).** Las decisiones se registran como ADR en
> [`docs/adr/`](adr/README.md). Los números (retención, intervalos, tamaños de lote) son
> puntos de partida que se validan midiendo, no afirmaciones.

## 1. Objetivos y lo que queda fuera

**Objetivos (MVP: Fases 1–4 + documentación básica)**

- Recolectar métricas SNMP (tráfico de interfaces, errores, estado operativo, CPU,
  memoria, uptime), syslog, y latencia y pérdida de paquetes por ICMP/TCP de los
  dispositivos de red.
- Llevar las muestras a TimescaleDB por un pipeline de ingesta que no depende del broker.
- Detectar anomalías en línea (picos de tráfico, caídas intermitentes de enlace,
  degradación gradual) con modelos cuya calidad se mide con una métrica por evento en un
  set sintético reservado **y** en el benchmark público NAB.
- Mandar alertas con contexto (Telegram, correo) con deduplicación, cooldown y una
  gráfica.
- Dashboard web en tiempo real.
- Todo corre en local con `docker compose up` sobre dispositivos simulados.

**Fuera de alcance (por ahora)**

- Despliegue en AWS, autoencoder LSTM, archivo en S3/Parquet → extensiones (Fase 3b / 5).
- Multi-tenancy, permisos más allá de un rol, alta disponibilidad del broker o de la
  base.
- Detección de anomalías sobre el texto de syslog (syslog solo aporta contexto a las
  alertas).
- Correr inferencia en la Raspberry Pi (el borde solo recolecta y reenvía).

## 2. Vista general del sistema

```mermaid
flowchart LR
    subgraph edge["Borde: Docker o Raspberry Pi (arm64)"]
        dev["Dispositivos de red reales"]
        sim["Simulador de dispositivos<br/>agente SNMP, emisor de syslog,<br/>eco UDP, inyección de fallas"]
        agent["netsight-agent<br/>sondeo SNMP, sonda ICMP/TCP,<br/>listener de syslog"]
    end

    subgraph bus["MessageBus (implementación con Redis Streams)"]
        streams[("metrics.v1<br/>syslog.v1<br/>anomalies.v1")]
    end

    subgraph core["Servicios centrales (backend/)"]
        writer["ingest-writer"]
        detector["detector<br/>(inferencia en línea)"]
        alerter["alerter<br/>(reglas, deduplicación, cooldown)"]
        api["FastAPI<br/>REST + WebSocket"]
    end

    db[("PostgreSQL + TimescaleDB<br/>hypertables, agregados continuos")]
    models[("Modelos<br/>entrenados y evaluados en ml/")]
    ui["Dashboard en React"]
    notify["Telegram, correo<br/>(SMTP local / SES en AWS)"]
    obs["Prometheus + Grafana<br/>(monitoreo del propio sistema)"]

    dev -- "SNMP, syslog, ICMP/TCP" --> agent
    sim -- "SNMP, syslog, eco UDP" --> agent
    agent -- "publica lotes" --> streams
    streams --> writer
    writer --> db
    streams --> detector
    models -. "se cargan al arrancar" .-> detector
    detector -- "filas de anomalías" --> db
    detector -- "eventos de anomalía" --> streams
    streams --> alerter
    alerter --> notify
    alerter -- "filas de alertas" --> db
    db --> api
    streams -- "lectura en vivo" --> api
    api <--> ui
    core -. "/metrics" .-> obs
    agent -. "/metrics" .-> obs
```

Propiedad clave: **el camino de detección no espera al camino de almacenamiento.** El
writer y el detector son grupos de consumidores independientes sobre el mismo stream,
así que un writer atrasado nunca retrasa una alerta, y el presupuesto de latencia de
alerta (< 5 s en p95) solo cubre bus → detector → alerter → notificador. El alerter sí
escribe unas cuantas filas por alerta (su estado y sus avisos, ADR-0014): con la base
caída los avisos se retrasan, y la alerta se pierde si la base tarda más de 1 hora en
volver. Hasta ese límite, el alerter recoge de la base las anomalías cuyo evento se perdió.

## 3. Componentes

| Componente | Ubicación | Corre en | Responsabilidad |
|---|---|---|---|
| `netsight-agent` | `collectors/` | Docker, Raspberry Pi (arm64) | Un proceso asyncio con recolectores enchufables (sondeo SNMP, sonda ICMP/TCP, listener de syslog por UDP). Configuración YAML validada con Pydantic. Calcula tasas a partir de los contadores en el borde (maneja el desbordamiento de Counter64 y los reinicios del equipo con `sysUpTime`). Búfer en memoria acotado cuando el bus no responde. |
| `netsight-simulator` | `collectors/` | Docker (solo desarrollo y demo) | Dispositivos virtuales con patrón de tráfico diario, ruido y fallas inyectables. Habla protocolos reales (ver §6). Escribe un registro de fallas (verdad de campo) que se usa para medir el retraso de detección. |
| `ingest-writer` | `backend/` | Docker | Consume `metrics.v1` / `inventory.v1` / `syslog.v1` y escribe en TimescaleDB con `INSERT ... SELECT unnest(...) ON CONFLICT DO NOTHING` por conjuntos (asyncpg). Idempotente por `(series_id, ts)`. |
| `detector` | `backend/` (usa `ml/`) | Docker (nunca en la Pi) | Mantiene un búfer circular por serie, calcula las **mismas** features que el entrenamiento fuera de línea (importadas de `netsight_ml`), puntúa, aplica histéresis para abrir, actualizar y cerrar anomalías y publica en `anomalies.v1`. Mide la latencia de inferencia. |
| `alerter` | `backend/` | Docker | Consume `anomalies.v1`. Reglas en YAML (severidad, tipo, métrica, dispositivo → canales), una alerta por serie con cooldown y espera antes del "resuelta", avisos guardados en la base y entregados con reintentos, y un barrido que recoge de la base las anomalías cuyo evento se perdió (ADR-0014). Mensaje en español con gráfica PNG y líneas de syslog cercanas, por Telegram (`sendPhoto`) y SMTP. Mide la latencia de alerta. |
| `api` | `backend/` | Docker | FastAPI: autenticación JWT, REST (paginación y filtros), feed en vivo por WebSocket (lee los streams sin grupo de consumidores para que cada réplica de la API vea todos los mensajes). |
| `frontend` | `frontend/` | nginx (estático) | React + TS + Vite, TanStack Query, ECharts. Login, vista general de dispositivos, detalle con gráficas y línea de tiempo de anomalías. |
| Observabilidad | `deploy/` | Docker | Prometheus raspa todos los servicios; dashboards de Grafana aprovisionados para throughput del pipeline, retraso de los consumidores y latencias de escritura, inferencia y alerta. Logs en JSON (structlog). |
| Receptor de correo | `deploy/` | Docker (solo local) | Mailpit como servidor SMTP local, con una interfaz web para mostrar los correos en el demo. El simulador, a su vez, imita la API de bots de Telegram en `/telegram`. |

`backend/` distribuye **una sola imagen** con varios puntos de entrada (`api`,
`ingest-writer`, `detector`, `alerter`) para mantener simples las construcciones y los
conjuntos de dependencias.

### API y feed en vivo

*(implementado en la Fase 2: `backend/src/netsight_backend/api/`, `frontend/`)*

| Endpoint (bajo `/api/v1`) | Para qué sirve |
|---|---|
| `POST /auth/login`, `/auth/refresh`, `/auth/logout`, `/auth/password`, `GET /auth/me` | Sesiones (ADR-0012) |
| `GET /devices` | Inventario con estado en vivo (`up` / `down` / `stale`), último CPU, memoria, RTT, pérdida, interfaces arriba y anomalías abiertas; búsqueda y filtro por estado |
| `GET /devices/{name}` | Detalle con sus interfaces y su último tráfico |
| `GET /devices/{name}/metrics` | Hasta 20 métricas en `[start, end)`, en columnas (`t[]`, `v[]`, `min[]`, `max[]`); la resolución `auto` elige crudo (≤ 6 h), buckets de 5 minutos (≤ 7 d) o por hora |
| `GET /anomalies`, `/alerts`, `/syslog` | Filtros (dispositivo, severidad, estado, origen, traslape de tiempo, texto) |
| `GET/POST/PATCH /users` | Administración (rol admin) |
| `WS /ws/live` | Lotes de métricas en vivo por dispositivo suscrito |
| `GET /healthz`, `/readyz`, `/metrics/` | Vida, disponibilidad (base + bus), Prometheus |

- **Paginación:** cursores keyset (base64 opaco de la llave de orden de la última fila),
  nunca `OFFSET`, para que las páginas sigan siendo consistentes mientras llegan filas
  nuevas.
- **Estado:** un dispositivo está `stale` cuando su última muestra de `snmp_up` tiene más
  de `NETSIGHT_STALE_AFTER_S` (120 s), `down` cuando esa muestra vale 0 y `up` en otro
  caso; los últimos valores salen de una sola consulta lateral acotada a los últimos 10
  minutos.
- **Feed en vivo:** cada proceso de la API corre un `LiveHub` que lee `metrics.v1` con
  `MessageBus.tail` (sin grupo de consumidores, así que cada réplica ve todos los
  mensajes) solo mientras haya al menos un cliente conectado; decodifica cada lote una
  vez y lo reparte a los clientes suscritos. Cada cliente tiene una cola acotada (1,000
  mensajes) que descarta el mensaje más viejo cuando se llena, así que un navegador lento
  nunca frena a los demás. La latencia de envío y los descartes se exportan como métricas
  de Prometheus.
- **Contrato:** los tipos de TypeScript del frontend se generan a partir del esquema
  OpenAPI de la API (`make api-types`); el CI falla si los tipos versionados se desvían
  de la API.
- **Servicio:** nginx sirve el dashboard ya construido y hace de proxy de `/api` (REST y
  WebSocket) en el mismo origen, así que la cookie de refresco es de primera parte y no
  hace falta CORS.

## 4. Bus de mensajes

Productores y consumidores solo ven esta interfaz (en el paquete compartido
`netsight_common.bus`); Redis es una implementación, en las pruebas unitarias se usa una
en memoria, y más adelante se puede agregar Kafka o MQTT sin tocar a quien la usa.

```python
class MessageBus(Protocol):
    async def publish(self, topic: str, payload: bytes) -> str: ...
    def consume(
        self, topic: str, group: str, consumer: str, *, max_batch: int, block_ms: int
    ) -> AsyncIterator[Sequence[Delivery]]: ...
    async def ack(self, topic: str, group: str, ids: Sequence[str]) -> None: ...
    def tail(self, topic: str) -> AsyncIterator[Delivery]: ...  # broadcast, no group
```

- **Semántica:** al menos una vez. Los consumidores son idempotentes (upserts en la base
  por `(series_id, ts)`; eventos de anomalía y de alerta por id de evento).
- **Implementación con Redis:** `XADD ... MAXLEN ~ N` (memoria acotada),
  `XREADGROUP BLOCK`, `XACK`, `XAUTOCLAIM` para recuperar mensajes de consumidores caídos,
  y un stream de mensajes muertos después de N entregas. El retraso de cada consumidor se
  exporta a Prometheus.
- **Contenido:** modelos Pydantic v2, versionados por el nombre del tópico
  (`metrics.v1`), codificados en JSON. Un mensaje = un **lote** de muestras de un sondeo a
  un dispositivo (reparte el costo fijo de cada mensaje; el piso de 50 mil métricas/min
  son ~833 muestras/s, es decir, unas cuantas decenas de mensajes por segundo). Se cambia
  a msgpack solo si la prueba de carga muestra que JSON es el cuello de botella.

## 5. Almacenamiento (TimescaleDB)

*(implementado en la Fase 1: `backend/src/netsight_backend/db/migrations/versions/0001_initial_schema.py`)*

- **Tabla de muestras angosta con un diccionario de series**: `series(id, device_id,
  interface_id?, metric)` con `UNIQUE NULLS NOT DISTINCT (device_id, interface_id,
  metric)`, y la hypertable `samples(series_id int, ts timestamptz, value double
  precision)`, con llave primaria `(series_id, ts)`. Filas pequeñas, cualquier métrica
  sin cambios de esquema, y encaja de forma natural con los modelos por serie. Las
  unidades se derivan del nombre de la métrica (`netsight_common.metrics.UNITS`), no se
  guardan en cada fila. No hay llave foránea de `samples` a `series` (costaría una
  búsqueda por cada fila insertada).
- Chunks de 1 día; compresión después de 3 días (`segmentby series_id`,
  `orderby ts DESC`); retención de 30 días para los datos crudos.
- Agregados continuos en tiempo real `samples_5m` (a partir de los crudos) y `samples_1h`
  (jerárquico, a partir de `samples_5m`) con avg/min/max/sum/count; retención de 180
  días y 2 años. Su ventana de refresco empieza 8 días atrás para que un backfill también
  se materialice. La API elige la resolución según el rango pedido (≤ 6 h crudo, ≤ 7 d
  de 5 minutos, si no, de 1 hora).
- Hypertable `syslog_events` (ts, received_at, dispositivo, agente, IP de origen,
  facility, severidad, app, mensaje), chunks de 7 días, comprimida después de 7 días,
  retención de 30 días.
- Tablas relacionales: `devices`, `interfaces`, `series` (Fase 1); `users` (hashes
  argon2id, roles `admin` / `viewer`, `token_version` para revocar), `anomalies` (una fila
  por evento: dispositivo, interfaz, métrica, tipo, severidad, puntaje, inicio/fin,
  `source` = `detector` o `ground_truth`, único `(source, external_id)`); `alerts` (una
  fila por alerta, con su llave de deduplicación, regla, canales y número de anomalías
  agrupadas; a lo más una activa por llave), `alert_anomalies` (qué anomalías agrupa cada
  alerta) y `notifications` (cada aviso por canal: tipo, estado, intentos, error y las
  marcas de tiempo para la latencia). Las reglas viven en `deploy/alerts/rules.yaml`, no
  en la base (ADR-0014).
- Un rol `NOLOGIN` `netsight_reader` tiene `SELECT` sobre las tablas de datos pero no
  sobre `users`; `netsight-migrate` crea dentro de él un rol con login para Grafana
  (dashboards de solo lectura).
- Migraciones con Alembic (motor asíncrono); el DDL propio de Timescale (hypertables,
  políticas, agregados) va como SQL explícito dentro de las migraciones.
  `netsight-migrate` espera a la base y la actualiza a la última versión; corre como un
  servicio de compose de una sola vez.
- **Camino de escritura:** `INSERT ... SELECT unnest(...) ON CONFLICT DO NOTHING` por
  conjuntos, así que un lote reenviado no hace daño. Los ids de dispositivos, interfaces
  y series se guardan en caché en el writer y expiran cada 10 minutos, así que los
  dispositivos borrados nunca reciben filas con ids viejos.
- **AWS (Fase 5):** `timescale/timescaledb` autogestionado en EC2 + EBS gp3, **no RDS**
  (RDS no soporta la extensión TimescaleDB) — ADR-0002.

## 6. Simulador de dispositivos

El simulador ejercita el código **real** del agente:

- Un agente SNMP (command responder de pysnmp, v2c y v3) que sirve valores de IF-MIB,
  HOST-RESOURCES-MIB y SNMPv2-MIB para N dispositivos virtuales. Los contadores son la
  integral de la tasa simulada, así que la lógica de tasas y desbordamientos del agente
  se prueba de verdad.
- Mensajes de syslog por UDP (por ejemplo, `LINK-3-UPDOWN` durante el flapping).
- Un endpoint de eco UDP por dispositivo virtual (RFC 862) con retraso y descartes
  inyectados, para que la sonda mida latencia y pérdida de punta a punta (el kernel
  responde el handshake TCP, así que no se le podría inyectar retraso ni pérdida). (ICMP
  no se puede falsear sin `tc netem`; ICMP sigue soportado para equipos reales.)
- Fallas: caída de enlace, saturación, pérdida de paquetes, flapping y degradación
  gradual, programadas a partir de una semilla y que también se pueden disparar con una
  pequeña API HTTP de control (útil para el video demo).
- Un **modo directo** que publica directo al bus, para las pruebas de carga (capacidad
  del pipeline, no del responder SNMP).

Los modelos de tráfico y de fallas viven en el paquete compartido
(`netsight_common.synth`), así que el simulador en línea y el generador del dataset
etiquetado fuera de línea en `ml/` usan el mismo proceso generativo, con semillas y
parámetros distintos para entrenamiento y prueba.

## 7. Detección de anomalías

Protocolo completo, configuración y resultados: [`docs/evaluation.md`](evaluation.md).

- Líneas base: z-score móvil (una hora) y el residuo STL contra una línea base diaria que
  se reajusta cada medianoche UTC. Modelo principal: un Isolation Forest sobre nueve
  features de ventana normalizadas por la línea base de cada serie (residuo, sus medias
  corta y larga, volatilidad, cambio de nivel, proporción de excedencias, cambios de
  estado, z móvil, hora del día).
- Los puntajes se convierten en una **rareza** (−log10 de qué tan seguido los datos
  normales de entrenamiento puntúan igual de alto), calibrada por métrica, así que un
  solo umbral por detector significa lo mismo para todas las métricas. Una anomalía se
  abre cuando dos de las últimas tres muestras lo superan y se cierra después de cuatro
  muestras tranquilas.
- **Evaluación por evento** (ADR-0003): una falla se detecta si se abre una anomalía en
  una serie afectada dentro de `[inicio, fin + 300 s]`; las demás aperturas se agrupan en
  eventos de falso positivo. Retraso de detección = primera apertura − inicio real.
- Los sets sintéticos de entrenamiento, validación y prueba usan semillas **y**
  parámetros de falla distintos; los umbrales se eligen en validación; el set de prueba
  se puntúa una sola vez.
- NAB se descarga al evaluar, en un commit fijo, se verifica contra un manifiesto
  SHA-256 y **no se copia al repositorio** (licencia MIT; el repositorio original sigue
  siendo la fuente de los datos). Su resultado se reporta sea cual sea.
- En línea, `netsight-detector` corre el mismo código un sondeo a la vez (ADR-0013). Por
  decisión del dueño, el modelo por defecto en línea es el z-score móvil, el mejor en el
  set de prueba.
- `make evaluate` reproduce todos los números de `docs/evaluation.md`.

## 8. Marcas de tiempo y definiciones de latencia

| Marca de tiempo | Quién la toma | Significado |
|---|---|---|
| `sampled_at` | agente | Cuándo se leyó el valor del dispositivo |
| `t_in` | Redis (id de la entrada del stream) | La muestra entra al pipeline (reloj del servidor, sin desfase del reloj del agente) |
| `detected_at` | detector | Se abrió el evento de anomalía |
| `notified_at` | alerter | La API de Telegram o el servidor SMTP aceptó la notificación |

- **Latencia de alerta** = `notified_at − t_in` de la muestra que disparó la anomalía.
  Meta: p95 < 5 s. Se exporta como histograma de Prometheus.
- **Retraso de detección** = timestamp de la primera muestra marcada − inicio real de la
  falla (verdad de campo del registro de fallas del simulador o del dataset etiquetado).
  Se reporta aparte.
- **Latencia de inferencia** = tiempo para calcular las features y puntuar un lote, por
  tamaño de lote.

## 9. Vistas de despliegue

- **Local:** un `compose.yaml` en la raíz que incluye `deploy/compose.yaml`, así que
  `docker compose up` desde la raíz del repo levanta todo (simulador, agente, Redis,
  TimescaleDB, workers, API, frontend, Prometheus, Grafana y Mailpit).
- **Borde:** solo la imagen del agente en una Raspberry Pi (arm64), apuntando a un bus
  remoto.
- **AWS (Fase 5, extensión):** variante económica (una EC2 t4g con compose) y variante
  "producción" (ECS para los servicios sin estado + EC2/EBS para Timescale). Graviton y
  la Pi son arm64, así que las imágenes multi-arquitectura sirven para ambos.

## 10. Estructura del repositorio

```
.
├── CLAUDE.md
├── README.md
├── pyproject.toml          # raíz del workspace de uv + config compartida de ruff/mypy/pytest
├── uv.lock
├── compose.yaml            # incluye deploy/compose.yaml
├── Makefile                # atajos: up, down, test, lint, evaluate, ...
├── .env.example
├── .pre-commit-config.yaml
├── .gitattributes          # finales de línea LF (host Windows, contenedores Linux)
├── libs/
│   └── common/             # netsight_common: esquemas de mensajes, MessageBus + Redis/en memoria,
│                           # utilidades de logs y métricas, synth (modelos de tráfico y fallas)
├── collectors/             # netsight_agent + netsight_simulator, Dockerfile, YAML de ejemplo
├── backend/                # netsight_backend: api/, db/, workers/; alembic/; Dockerfile
├── ml/                     # netsight_ml: features, modelos, evaluación, NAB
├── frontend/               # React + TS + Vite
├── infra/terraform/        # vacío hasta la Fase 5
├── deploy/                 # compose.yaml, prometheus/, aprovisionamiento de grafana/
├── docs/                   # architecture.md, adr/, evaluation.md, benchmarks/, PROGRESS.md
└── .github/workflows/
```

Cada directorio de Python es miembro de un solo **workspace de uv** con su propio
`pyproject.toml`, estructura `src/` y `tests/`. Lo único que se agrega a la estructura de
`CLAUDE.md` es `libs/common/`: el agente debe seguir siendo ligero para la Pi (sin
FastAPI ni SQLAlchemy), así que el código que comparten el agente, el simulador, el
backend y ml vive ahí.

## 11. Decisiones clave → ADR

| # | Decisión | Estado |
|---|---|---|
| [0001](adr/0001-redis-streams-behind-messagebus.md) | Redis Streams detrás de una interfaz `MessageBus`, al menos una vez + consumidores idempotentes | aceptado |
| [0002](adr/0002-timescaledb-self-managed-not-rds.md) | TimescaleDB autogestionado en EC2 + EBS gp3, no RDS | aceptado |
| [0003](adr/0003-event-level-evaluation-metric.md) | Precision/recall/F1 por evento con una ventana de tolerancia explícita | aceptado |
| [0004](adr/0004-narrow-samples-hypertable.md) | Hypertable `samples` angosta + diccionario `series` | aceptado |
| [0005](adr/0005-single-edge-agent.md) | Un solo agente de borde con recolectores enchufables; tasas calculadas en el borde | aceptado |
| [0006](adr/0006-simulator-real-protocols.md) | El simulador habla protocolos reales (SNMP/syslog/eco UDP) + modo directo para pruebas de carga | aceptado |
| [0007](adr/0007-uv-workspace-monorepo.md) | Monorepo con workspace de uv y un paquete compartido `libs/common` | aceptado |
| [0008](adr/0008-detection-independent-from-storage.md) | El camino de detección no depende del camino de escritura | aceptado |
| [0009](adr/0009-email-via-smtp-everywhere.md) | Correo por SMTP en todos lados (Mailpit en local, interfaz SMTP de SES en AWS) | aceptado |
| [0010](adr/0010-echarts-for-time-series.md) | ECharts para las gráficas de series de tiempo (series grandes, zoom) | aceptado |
| [0011](adr/0011-defer-parquet-archival.md) | El archivo en S3/Parquet se pospone a la Fase 5 | aceptado |
| [0012](adr/0012-jwt-access-and-refresh-tokens.md) | Tokens de acceso JWT de vida corta en memoria, token de refresco en una cookie HttpOnly | aceptado |
| [0013](adr/0013-online-detector.md) | Detector en línea: modelo entrenado al construir la imagen, estado por serie, líneas base diarias | aceptado |
| [0014](adr/0014-alerting-rules-dedup-outbox.md) | Alertas: reglas en YAML, una alerta por serie con cooldown, avisos en la base (outbox) | aceptado |

Herramientas por defecto: Python 3.12 (`requires-python = ">=3.12,<3.13"`), uv, ruff
(lint y formato), mypy `--strict` (tipado de pydantic y SQLAlchemy 2), pytest +
pytest-asyncio + coverage (≥ 70 % en `backend/` y `ml/`), TypeScript `strict`, ESLint,
Prettier, Vitest, pre-commit y Conventional Commits.

Idioma: el código, los comentarios, los nombres y los logs están en inglés; la
documentación, los mensajes de commit y todo lo que lee el operador (dashboard,
resúmenes de anomalías, alertas) están en español.
