# NetSight — Bitácora de avance

> Lee este archivo y `CLAUDE.md` al iniciar cada sesión. Actualízalo al cerrar una fase
> o al terminar una sesión: qué se hizo, decisiones, qué falta y números medidos.

## Estado actual

- **Fase:** 4 — Alertas — **terminada** (2026-12-24), rama `feat/phase-4-alerts`,
  fusionada a `main`.
  Latencia de alerta p95 0.24 s (meta < 5 s).
- **Corrección posterior:** tasas falsas tras suspender el equipo y línea base robusta
  (ADR-0015), rama `fix/tasas-tras-suspension`.
- **Siguiente:** Fase 6 — Documentación (README final, guion del demo de 3 minutos), la
  última del MVP. Las extensiones (Fases 3b y 5) esperan a que el MVP esté cerrado y a la
  confirmación del dueño.

## Lista de fases

MVP

- [x] Fase 0 — Entorno y plan
- [x] Fase 1 — Ingesta (recolectores, simulador, bus, writer, syslog)
- [x] Fase 2 — API y dashboard (API REST + WebSocket, autenticación JWT, dashboard en React)
- [x] Fase 3 — Detección de anomalías (líneas base, Isolation Forest, evaluación por evento, NAB)
- [x] Fase 4 — Alertas (reglas, deduplicación, cooldown, Telegram, correo)
- [ ] Fase 6 — Documentación (README, ADR, guion del demo)

Extensiones (solo cuando el MVP esté cerrado **y** confirmado)

- [ ] Fase 3b — Autoencoder LSTM
- [ ] Fase 5 — AWS (Terraform, CI/CD a ECR, prueba de carga, archivo en Parquet, costos)

## Entorno — 2026-12-18

Equipo: Windows 11, Intel i5-1240P (16 núcleos lógicos, x86_64), 15.7 GB de RAM,
~250 GB libres.

| Herramienta | ¿Necesaria? | Versión | Estado |
|---|---|---|---|
| Docker Desktop | sí | engine 29.2.1, Compose v5.0.2, buildx v0.31.1 | OK; buildx soporta linux/arm64. Docker Desktop se inicia desde una terminal normal, no desde el shell aislado del agente. |
| Python 3.12 | sí | 3.12.16 (manejado por uv) | Instalado con `uv python install 3.12`; los Python 3.13–3.15 del sistema no se tocaron |
| uv | sí | 0.14.0 | Instalado (winget `astral-sh.uv`) |
| GNU make | sí | 4.4.1 | Instalado (winget `ezwinports.make`) |
| Node LTS | sí | 26.15.1 "Lithium" | Instalado (winget `OpenJS.NodeJS.LTS`) |
| pre-commit | sí | — | Dependencia de desarrollo del workspace de uv |
| git / GitHub CLI | sí | 2.55 / 2.101 (autenticado) | OK. Repositorio en GitHub desde el 2026-12-23 |
| Terraform, AWS CLI | Fase 5 | — | No instalados (no hacen falta hasta la Fase 5) |
| Locust / k6 | Fase 5 | — | No instalados (Locust con uv cuando haga falta) |

## Decisiones

Todas aceptadas y registradas en [`docs/adr/`](adr/README.md):

- ADR-0001 Redis Streams detrás de `MessageBus` · ADR-0002 Timescale en EC2/EBS, no RDS ·
  ADR-0003 F1 por evento con ventana de tolerancia · ADR-0004 hypertable `samples`
  angosta · ADR-0005 un solo agente de borde, tasas en el borde · ADR-0006 simulador con
  protocolos reales + modo directo · ADR-0007 workspace de uv + `libs/common` · ADR-0008
  detección independiente del almacenamiento · ADR-0009 SMTP en todos lados (Mailpit /
  SES) · ADR-0010 ECharts · ADR-0011 archivo en Parquet pospuesto a la Fase 5 (todas del
  2026-12-18) · ADR-0012 token de acceso JWT en memoria y token de refresco en una cookie
  HttpOnly (2026-12-20) · ADR-0013 detector en línea: modelo entrenado al construir la
  imagen, estado por serie, líneas base diarias (2026-12-23; precisa el ADR-0008; el
  ADR-0003 recibió sus parámetros exactos) · ADR-0014 alertas: reglas en YAML, una
  alerta por serie con cooldown y espera antes del "resuelta", avisos en la base
  (2026-12-24) · ADR-0015 tasas con el reloj del equipo y línea base con media recortada
  (2026-12-24; precisa los ADR-0005 y ADR-0013).
- La raíz del repo es esta carpeta (`Monitoreo/`). Repositorio en GitHub (dueño,
  2026-12-23): <https://github.com/Luiscolio243/netsight>, **público**, licencia MIT. Los
  commits usan la dirección noreply de GitHub (`git config user.email` local); el
  historial se reescribió con ella antes del primer push, así que cambiaron los hashes de
  los commits anteriores al 2026-12-23.
- **Idioma (dueño, 2026-12-20 y 2026-12-23):** todo lo que lee el operador va en español
  (`es-MX`): el dashboard, los resúmenes que el sistema escribe para las anomalías y, en
  la Fase 4, los mensajes de alerta. Desde el 2026-12-23 también la documentación
  (README, `docs/`, ADR, esta bitácora), la descripción del repo en GitHub y los
  mensajes de commit. El código, los comentarios, los nombres, los logs y los nombres de
  archivo siguen en inglés. El historial ya publicado no se reescribe. Los códigos de la
  API (`link_down`, `cpu_pct`, …) se traducen en un solo lugar,
  `frontend/src/lib/labels.ts`; el texto de syslog de los equipos se muestra tal como lo
  manda el equipo.

Pendiente del dueño:

- Bot de Telegram real y destinatarios del correo: opcionales. Sin cambios, los avisos
  van al Telegram simulado del simulador y a Mailpit. Para un bot real, el dueño pone
  `TELEGRAM_API_BASE`, `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` en su `.env` (nunca en
  el repo; pasos en el README) y `ALERT_EMAIL_TO` para el correo.

## Números medidos

| Métrica | Meta | Valor | Dónde se midió |
|---|---|---|---|
| F1 por evento, set sintético de prueba (Isolation Forest) | ≥ 0.85 | **0.888** (P 0.799, R 1.000) en Windows; 0.876 en Linux, el modelo desplegado. z-score móvil 0.955 y STL 0.813 en ambos ([detalle](evaluation.md)) | `make evaluate` con la línea base del ADR-0015 (2026-12-24), segunda vez que se puntúa el test; en la Fase 3: 0.870 / 0.898 / 0.955 / 0.833 |
| F1 por evento, NAB | reportar con honestidad | z-score 0.333 · Isolation Forest 0.189 (Linux 0.172) · STL 0.171 · bosque por serie 0.127; 99 de 116 ventanas puntuadas | ADR-0015; en la Fase 3: 0.333 · 0.232 (0.255) · 0.038 · 0.128 |
| Retraso de detección, test sintético (mediana / p95) | reportar | Isolation Forest 28 s / 73 min (3 de 22 degradaciones marcadas solo después de terminar); z-score 26 s / 2.1 min | ADR-0015; en la Fase 3 el bosque dio 27 s / 89 min (8 de 22) |
| Caída de enlace inyectada → anomalía abierta (stack en vivo) | reportar | 16.6–17.1 s | Fase 3, prueba de integración (local y CI) |
| Latencia de inferencia, un sondeo de un dispositivo (22 series, 1 núcleo) | reportar | p50 7.5–8.0 ms · p95 10.4–13.7 ms fuera de línea (varía con la carga del equipo); en vivo p50 7.6 ms · p95 9.9 ms | Fase 3, `make evaluate` y stack en vivo |
| Detección en vivo, 1 h del stack de compose (Isolation Forest) | reportar | 5/5 fallas, 1 evento de falsa alarma (0.10 por dispositivo-hora), retraso mediano 25 s; entrada al bus → anomalía guardada y publicada ≤ 50 ms | Fase 3, `make live-detection` |
| Latencia de alerta p95 (entrada de la muestra al bus → el canal acepta el aviso) | < 5 s | **0.24 s** (p50 0.20 s, máximo 0.35 s; Telegram y correo p95 0.24 s; 40 avisos de 20 caídas de enlace, todos al primer intento). Con la suite del frontend corriendo en paralelo en el mismo equipo: p95 2.88 s, máximo 4.51 s ([detalle](benchmarks/README.md#latencia-de-alerta-fase-4-local)) | Fase 4, `make bench-alerts`; también en la prueba de integración |
| Caída de enlace inyectada → aviso enviado | reportar | p50 23.7 s · p95 28.6 s (incluye el sondeo de 15 s y la confirmación del detector: inicio de la falla → anomalía guardada, p50 23.5 s) | Fase 4, `make bench-alerts` |
| Ingesta máxima sostenida (local, 1 writer) | ≥ 50,000 métricas/min | **~1.5 M muestras/min**, latencia de ingesta p95 0.74 s ([detalle](benchmarks/README.md)) | Benchmark local de la Fase 1 (2026-12-20); la Fase 5 lo repite en AWS |
| Latencia de ingesta a la tasa de la flota simulada (entrada al bus → commit) | reportar | p50 7.6 ms · p95 15 ms · p99 20 ms (10 dispositivos, ~1,780 muestras/min) | Fase 1 |
| Caída de enlace inyectada → visible en TimescaleDB | reportar | 5–14 s (acotado por el intervalo SNMP de 15 s) | Pruebas de integración de las Fases 1–3 |
| Latencia de la API, peticiones del dashboard (p95, secuencial, local) | reportar | 15–19 ms en listas y detalle; métricas 26–60 ms según el rango (1 h crudo 31 ms, 7 d de 5 minutos 60 ms) ([detalle](benchmarks/README.md#api-y-feed-en-vivo-fase-2-local)) | Fase 2, `make bench-api` |
| Retraso del envío en vivo, entrada a Redis → cliente WebSocket | reportar | p50 2.1 ms · p95 4.4 ms (10 dispositivos, 60 s); 2–4 ms a través de nginx | Benchmark e integración de la Fase 2 |
| Bundle del dashboard (gzip) | reportar | 99 kB al inicio (login, vista general) + 174 kB de la página de dispositivo con ECharts, cargada bajo demanda | Build de la Fase 2 |
| Cobertura de pruebas | ≥ 70 % en `backend/` y `ml/` | Fase 4: backend 96 %, ml 97 %, total 94 % (352 pruebas de Python); frontend 97.7 % de sentencias (88 pruebas); 11 pruebas de integración con compose. Fase 3: backend 96 %, ml 97 % (281 pruebas). Fase 2: backend 97 %, 214 pruebas | Fases 2–4 |
| Tamaño de la imagen del backend | reportar | 675 MB (286 MB antes del stack de ML) | Build de la Fase 3 |

## Bitácora de sesiones

### 2026-12-18 — Fase 0

- Se revisó el entorno de desarrollo; se instalaron uv, Python 3.12 (con uv), GNU make y
  Node 26 LTS después de la aprobación.
- Se escribieron `CLAUDE.md`, `docs/architecture.md` (aceptada), los ADR-0001 … ADR-0011
  y este archivo.
- `git init` en `main`; se agregaron `.gitignore`, `.gitattributes` (LF) y
  `.editorconfig`.
- Pendiente en ese momento: revisar el engine de Docker (buildx arm64) y la confirmación
  del dueño para el plan de la Fase 1.

### 2026-12-19 / 20 — Fase 1 (ingesta)

Hecho (rama `feat/phase-1-ingestion`, fusionada a `main`):

- `libs/common`: esquemas de mensajes (pydantic v2, inmutables), protocolo `MessageBus`
  con implementaciones en Redis Streams y en memoria, un `StreamConsumer` genérico (ack
  después del éxito, recuperación de mensajes atorados, tópico de mensajes muertos,
  espera al broker al arrancar), logs en JSON y modelos sintéticos compartidos de
  tráfico y fallas.
- Agente de borde (`netsight-agent`): configuración YAML (dispositivos, SNMP v2c/v3,
  sondas, intervalos; secretos solo por variables de entorno), sondeo SNMP con asyncio y
  GETBULK y conversión de contador a tasa en el borde (contempla desbordamientos y
  reinicios), sondas ICMP/TCP/eco UDP, listener de syslog por UDP (RFC 5424, RFC 3164,
  Cisco IOS) y un publicador con búfer que descarta lo más viejo cuando el bus está
  caído.
- Simulador (`netsight-simulator`): un agente SNMP real por dispositivo virtual (v2c +
  v3 authPriv), eco UDP con RTT y pérdida simulados, syslog en cambios de enlace y picos
  de CPU, calendario de fallas determinista por día + API HTTP de control, registro JSONL
  de verdad de campo, backfill de 2 días de una sola vez, modo directo para pruebas de
  carga y generador de `agent-config`.
- Backend: migración de Alembic (hypertables, compresión, retención, agregados
  continuos en tiempo real de 5 min / 1 h), `netsight-migrate` y `netsight-writer`
  (inserts por conjuntos idempotentes, cachés de ids con expiración, histogramas de
  latencia).
- `docker compose up` desde la raíz del repo: TimescaleDB, Redis, migrate, writer,
  simulador, backfill, agente, Prometheus y Grafana (dashboards del pipeline y de
  dispositivos).
- Pruebas: unitarias, de punta a punta con protocolos reales (agente ↔ simulador por
  SNMP/UDP), de base de datos contra TimescaleDB (`NETSIGHT_TEST_DATABASE_URL`), de
  integración con compose (`make test-integration`) y el benchmark de ingesta
  (`make bench-ingest`).
- Workflow de CI (`.github/workflows/ci.yml`): lint, formato y tipos; pruebas con
  servicios de Redis y Timescale + umbral de cobertura del backend; prueba de
  integración con compose; construcción de imágenes multi-arquitectura (amd64 + arm64,
  sin push). En ese momento no había corrido porque el repositorio no tenía remoto en
  GitHub.

Decisiones tomadas durante la fase:

- Eco UDP en vez de eco TCP para las sondas simuladas (enmienda al ADR-0006).
- Las escrituras usan `INSERT ... SELECT unnest(...) ON CONFLICT DO NOTHING` en vez de
  `COPY`, para seguir siendo idempotentes ante reenvíos (arquitectura §5).
- Los puertos del host son por defecto 5434 (Timescale), 6380 (Redis), 8091 (API del
  simulador), 9090, 3000 y 9103, todos ligados a 127.0.0.1 y configurables en `.env`
  (5432 y 8090 estaban ocupados en esta máquina; 15432 cayó en un rango reservado por
  Windows).
- La librería SNMP necesita `cryptography` para la privacidad de SNMPv3 (AES); se agregó
  como dependencia.

Pendiente / limitaciones conocidas:

- Después de cambiar `SIM_SEED` o `SIM_DEVICES`, corre `make agent-config` (el CI revisa
  que el archivo versionado coincida con los valores por defecto).
- La latencia de ingesta crece con la carga (un writer, lotes de 500 mensajes); agrega
  consumidores writer si una fase posterior lo necesita.

### 2026-12-20 — Fase 2 (API y dashboard)

Hecho (rama `feat/phase-2-api-dashboard`, fusionada a `main`):

- Base de datos: migración 0002 con `users`, `anomalies`, `alerts` y el rol de solo
  lectura `netsight_reader` (sin acceso a `users`). `netsight-migrate` crea el primer
  admin (`NETSIGHT_BOOTSTRAP_ADMIN_*`, nunca sobrescribe un usuario existente) y el rol
  de login de Grafana. Grafana ahora lee con ese rol.
- `MessageBus.tail`: lee después de un cursor sin grupo de consumidores (`XREAD` de
  Redis y su equivalente en memoria), cubierto por las pruebas de contrato compartidas
  del bus.
- API (`netsight-api`, FastAPI, puerto 8000): autenticación (argon2id, JWT de acceso de
  15 min + cookie de refresco de 7 d con rotación, revocación con `token_version`, límite
  de intentos de login, ADR-0012); dispositivos con estado en vivo, detalle del
  dispositivo, métricas con resolución automática y límite de puntos, anomalías,
  alertas, syslog y administración de usuarios; paginación keyset; `/healthz`,
  `/readyz`, `/metrics/` (latencia por ruta, clientes WebSocket, latencia de envío,
  descartes). `WS /ws/live`: autenticación en el primer mensaje, suscripciones por
  dispositivo, renovación del token en el socket, un lector del bus por proceso y colas
  acotadas por cliente.
- `netsight-seed-demo` / `make seed-demo-anomalies`: carga el calendario de fallas del
  simulador como anomalías `ground_truth` (upsert idempotente); el simulador ahora
  reconstruye su historia de fallas para cualquier ventana de hasta 31 días.
- Dashboard (`frontend/`, puerto 8081): Vite 8, React 19, TypeScript estricto (5.9 —
  typescript-eslint y openapi-typescript todavía no soportan TS 7), TanStack Query,
  React Router 8, ECharts 6 (solo el núcleo y la gráfica de líneas, con carga diferida).
  Páginas: login, vista general de dispositivos (resumen de la flota, inventario con
  búsqueda y filtro por estado, anomalías recientes) y detalle de dispositivo (rangos de
  1 h a 30 d, selector de interfaz, gráficas de tráfico / utilización / estado del
  enlace / CPU y memoria / latencia / pérdida con las anomalías sombreadas, puntos en
  vivo en los rangos crudos, una tabla de último/mínimo/máximo bajo cada gráfica, línea
  de tiempo de anomalías, interfaces y syslog). Temas claro y oscuro según el sistema
  operativo; paleta de gráficas validada; colores de estado siempre con ícono y
  etiqueta. Tipos generados a partir del esquema OpenAPI.
- nginx (sin privilegios) sirve el build, hace de proxy de REST + WebSocket en el mismo
  origen y pone CSP, `X-Frame-Options`, `nosniff` y encabezados de caché.
- Pruebas: unitarias de la API, de base de datos y de WebSocket; Vitest con Testing
  Library y MSW (REST y WebSocket simulados a nivel de red); 4 pruebas de integración
  nuevas con compose (encabezados del dashboard, login → navegar → refrescar a través de
  nginx, una muestra en vivo por el WebSocket, el rol de solo lectura no puede leer
  `users` ni borrar). `make bench-api`.
- CI: job del frontend (lint, Prettier, tipos, pruebas con umbrales de cobertura, build,
  tamaño del bundle en el resumen del job), revisión de que los tipos coincidan con
  OpenAPI, imagen `web` en la matriz multi-arquitectura. Pre-commit corre Prettier,
  ESLint y `tsc` sobre los archivos del frontend.

Decisiones tomadas durante la fase:

- ADR-0012 (tokens). El WebSocket se autentica con su primer mensaje, nunca con un token
  en la URL.
- El estado del enlace agregado por buckets se muestra como **% de disponibilidad** (el
  promedio de una serie 0/1 en un bucket), no como arriba/abajo.
- Una gráfica por medida (nunca dos ejes Y); los pares Entrada/Salida y CPU/Memoria
  comparten unidad.
- La página de dispositivo se carga aparte para que el login y la vista general carguen
  sin ECharts.
- Los secretos vacíos que pasa compose (`VAR: ${VAR:-}`) cuentan como no definidos (bug
  encontrado cuando la API arrancó por primera vez en compose).
- Después de la revisión del dueño, el dashboard se tradujo al español (ver Decisiones →
  Idioma), incluidos los nombres de los meses en ECharts y la hora en formato de 24
  horas; los resúmenes de las anomalías del demo también están en español. Costo:
  +1 kB gzip.

Pendiente / limitaciones conocidas:

- Sin `NETSIGHT_JWT_SECRET` en `.env`, cada reinicio de la API cierra la sesión de todos
  (se genera una llave aleatoria). Defínelo en local para conservar las sesiones entre
  `make up`.
- Cerrar sesión borra la cookie del navegador, pero no revoca el token de refresco en el
  servidor (ver ADR-0012).
- Las vistas de 7 d / 30 d muestran ~2 días de datos en un stack nuevo (lo que dura el
  backfill).
- `alerts` está vacía hasta la Fase 4; el dashboard todavía no muestra alertas.
- La administración de usuarios existe solo en la API (no hay página); el dashboard es
  de solo lectura.

### 2026-12-21 / 23 — Fase 3 (detección de anomalías)

Hecho (rama `feat/phase-3-detection`, fusionada a `main`):

- `ml/` (paquete `netsight-ml`): modelo vectorizado de dispositivos (con prueba de
  paridad contra el simulador), medido como mide el agente (contadores enteros, cargas
  de CPU enteras, sondas de cinco ecos); tres splits etiquetados (entrenamiento /
  validación / prueba) con semillas, flotas y parámetros de falla distintos; z-score
  móvil, residuo STL e Isolation Forest sobre nueve features de ventana; calibración de
  rareza por métrica sobre datos normales de entrenamiento; histéresis de dos de tres;
  métrica por evento (ADR-0003) con tolerancia de 300 s y grupos de falsas alarmas que no
  se encadenan; ajuste de umbrales en validación; NAB en un commit fijo con un manifiesto
  SHA-256 (licencia MIT, sin copiarlo al repo); generador del reporte y gráficas.
  `make train`, `make evaluate`, `make nab-download`.
- El protocolo y la configuración congelada se versionaron **antes** de puntuar el set de
  prueba (`99c3ea9`); el set de prueba se puntuó una vez (`a18c735`), y una segunda
  corrida en la misma máquina reprodujo todos los números.
- Worker `netsight-detector`: su propio grupo de consumidores creado al final del
  stream, líneas base ajustadas con tres días de historia de la base al arrancar y
  reajustadas después de cada medianoche UTC, series frías reintentadas a los 15 s y
  luego con intervalos que se duplican hasta 10 minutos (un ajuste necesita historia
  hasta 5 minutos antes del momento actual), escrituras de anomalías idempotentes con
  resúmenes en español, eventos `anomalies.v1` que llevan la hora de entrada a Redis de la
  muestra que abrió la anomalía (latencia de alerta de la Fase 4) y métricas de
  Prometheus en el puerto 9104. ADR-0013.
- El backfill del simulador ahora lleva el ruido de medición del agente, así que las
  líneas base ajustadas con historia de backfill tienen la escala de los datos en vivo.
- Imagen del backend: una etapa `model` entrena el bundle al construir la imagen, en la
  arquitectura de la máquina que construye (73 s en 16 núcleos); servicio `detector` en
  compose; job de Prometheus; umbral de cobertura de `ml/` en el CI; revisiones del
  detector y de la detección en vivo en las pruebas de integración.
- Dashboard: etiquetas en español para los tipos de anomalía del detector.

Decisiones tomadas durante la fase:

- Los umbrales son rarezas (−log10 de la excedencia en datos normales de
  entrenamiento), uno por detector, elegidos en validación; los empates se van al umbral
  más alto.
- Un solo Isolation Forest compartido por todas las familias de métricas, entrenado con
  filas sin etiquetar y calibrado con filas limpias; las cinco iteraciones de diseño,
  todas sobre validación, están en `docs/evaluation.md`.
- Después de ver los resultados del test, el dueño eligió el z-score móvil como modelo
  por defecto en línea (2026-12-23); `NETSIGHT_MODEL=iforest` corre el bosque. El
  ADR-0013 registra por qué.
- Las filas de NAB usan sin cambios la calibración y los umbrales sintéticos, más un
  bosque por serie; no se calcula el puntaje oficial de NAB.

Pendiente / limitaciones conocidas:

- La línea base STL diaria absorbe la falla de un día anterior a la misma hora
  (documentado en `docs/evaluation.md`); para medir una corrección con honestidad hace
  falta un split de prueba nuevo.
- El entrenamiento no es idéntico bit a bit entre sistemas operativos (diferencias de
  libm cambian el último dígito de los datos sintéticos): los números de Linux están en
  `docs/evaluation.md`.
- Cuando termina una anomalía, las features de ventana pueden reabrir en línea una
  anomalía de seguimiento corta; la deduplicación de la Fase 4 tiene que absorberla.
- Todas las métricas alarman en ambas direcciones. Las reglas de la Fase 4 no deberían
  notificar "por debajo de lo normal" en jitter, RTT, pérdida ni tasas de error (la única
  falsa alarma en vivo fue de ese tipo).
- Nota del stack local: el stack tuvo un hueco de 4 días sin datos (equipo suspendido),
  así que todas las series quedaron frías después de la actualización. El hueco se
  rellenó con un backfill del simulador de una sola vez (2026-12-21 01:53 → 12-24 02:21,
  pasos de 60 s). Después de un hueco largo, `make clean && make up` es la forma
  documentada de empezar de nuevo (ADR-0013).

### 2026-12-23 — Repositorio, primeros CI e idioma

- Primeros runs del CI (GitHub Actions):
  1. Todos los jobs de Python fallaron al prepararse: `astral-sh/setup-uv@v10` no existe,
     porque la acción no publica etiquetas de versión mayor después de v7. Se fijó a
     `v10.4.2`.
  2. Pasaron lint, tipos, pruebas con cobertura, OpenAPI, frontend y las cuatro
     imágenes multi-arquitectura. La prueba de integración con compose falló en las dos
     pruebas del detector: en un stack nuevo el detector arrancaba mientras el writer
     todavía guardaba el backfill, no ajustaba nada y solo reintentaba 10 minutos
     después. Se corrigió con reintentos a los 15 s con intervalos que se duplican y una
     revisión de que la historia esté al día (ADR-0013). Antes de subirlo se comprobó en
     un proyecto de compose nuevo y aislado (`netsight-ci`, otros puertos): el detector
     se calentó 62 s después de arrancar y pasaron las 10 pruebas de integración.
  3. Desde la corrección, el CI de `main` pasa completo (9 de 9 jobs; 281 pruebas de
     Python; caída de enlace → anomalía en 17.1 s en el runner).
- Por decisión del dueño, la documentación, la descripción del repo y los mensajes de
  commit pasan a español; el código y sus comentarios siguen en inglés (ver Decisiones
  → Idioma). El generador de `docs/evaluation.md` y las etiquetas de sus gráficas
  también se pasaron a español, y `make evaluate` se volvió a correr para regenerarlos:
  todos los números de calidad salieron idénticos; solo cambiaron los tiempos (la
  latencia de inferencia dio p95 13.7 ms con el equipo cargado, contra 10.4 ms antes).

### 2026-12-24 — Fase 4 (alertas)

Qué se hizo:

- **Worker `netsight-alerter`** (`backend/.../workers/alerter.py`): consume
  `anomalies.v1` en su propio grupo, aplica las reglas de `deploy/alerts/rules.yaml` y
  entrega los avisos con varios trabajadores, reintentos con backoff y un barrido de
  avisos vencidos o huérfanos. Exporta en `:9105` la latencia de alerta por canal, el
  tiempo de envío, los avisos por resultado, las transiciones y la cola de entrega.
- **Estado en la base** (migración `0003_alert_state`): `alerts` gana interfaz, métrica,
  tipo, ocurrencias y canales, con a lo más una alerta activa por llave; tablas nuevas
  `alert_anomalies` y `notifications` (outbox de avisos).
- **Reglas, deduplicación y cooldown** (`alerts/rules.py`, `alerts/store.py`): una alerta
  por `dispositivo|interfaz|métrica`, cooldown de 15 min que reabre la misma alerta, el
  "resuelta" espera 5 min y se cancela si la alerta vuelve, avisos "Volvió" y "Subió a".
  Las mejoras de latencia, jitter, pérdida y errores (`below_normal`) no crean alerta
  (siguen visibles como anomalías). Las anomalías de tráfico de una interfaz cuyo enlace
  está caído se agrupan en la alerta del enlace sin aviso; los errores y descartes sí
  avisan (decisiones del dueño, 2026-12-24). Detalle y razones en el ADR-0014.
- **Mensaje y gráfica** (`alerts/text.py`, `alerts/chart.py`): español, severidad,
  desde cuándo, valor contra lo normal, rareza, syslog cercano y enlace al panel; PNG de
  matplotlib con hoy contra ayer y la franja de la anomalía.
- **Canales** (`alerts/notify.py`): Telegram (`sendPhoto`, espaciado de envíos, 429 con
  `retry_after`, token fuera de los errores) y SMTP (texto + HTML con la gráfica
  incrustada). En compose: Mailpit (`:8025`) y un Telegram simulado en el simulador
  (`:8091/telegram/messages`), así que todo corre sin credenciales.
- **API y panel:** `GET /alerts` devuelve los avisos de cada alerta con su estado,
  intentos, error y latencia; sección **Alertas** en el dashboard (filtros por estado y
  severidad, último aviso por canal, historial) y alertas en el detalle del dispositivo.
- **Medición:** `make bench-alerts` (20 caídas de enlace) y una prueba de integración con
  compose que inyecta un `link_down` y comprueba el correo en Mailpit, la foto en el
  Telegram simulado y la latencia < 5 s.

Decisiones y hallazgos al probar en el stack:

- El primer arranque del alerter leyó `anomalies.v1` desde el principio y mandó avisos de
  anomalías de horas antes (latencias de 1.6 a 2.3 h). Se corrigió en dos partes: el
  grupo nuevo empieza al final del stream, y una anomalía que ya terminó cuando llega su
  evento se registra como alerta resuelta sin avisar. Las 24 alertas de esa corrida se
  borraron del stack local.
- httpx registra cada URL a nivel `INFO`, y la URL de Telegram lleva el token: su log
  quedó en `WARNING`.
- Algunos clientes de correo mostraban la gráfica como adjunto: ahora va con disposición
  `inline`.
- Cada caída de enlace mandaba además una o dos advertencias por correo, porque el
  tráfico de la interfaz cae a cero en el mismo sondeo o en el siguiente. Por decisión del
  dueño, esas anomalías se agrupan ahora en la alerta del enlace sin aviso, y el detector
  publica primero el estado del enlace dentro de cada sondeo (ADR-0014).
- La primera versión de esa agrupación abarcaba cualquier métrica de la interfaz y dejó
  sin aviso dos picos de errores de entrada en `core-rtr-05` durante el benchmark. Se
  limitó al tráfico (decisión del dueño). Comprobado en el stack con el enlace ya en
  alerta: 4 de 6 picos de errores mandaron su propio correo; los otros 2 los calló la
  línea base inflada que se describe en los pendientes.
- Dos pruebas del detector de la Fase 3 fallaban en Windows con el equipo cargado:
  esperaban tiempos fijos más cortos que un ajuste de línea base (0.18–0.23 s). Ahora
  esperan la condición y revisan los intervalos pedidos, no el reloj.
- La gráfica de un enlace recién caído era un punto pegado al borde: el último estado se
  prolonga hasta el borde, la franja de la anomalía tiene un ancho mínimo y queda un
  margen a la derecha.

Qué falta o queda fuera:

- Agrupar por causa raíz en general (una caída de equipo completo todavía da varias
  alertas: SNMP, sondas, interfaces), silencios y ventanas de mantenimiento, y editar
  reglas desde el panel: fuera del MVP.
- Suspender el equipo dejaba tasas falsas que inflaban la línea base y callaban fallas
  reales: corregido el mismo día (ver la entrada siguiente y el ADR-0015).
- Pruebas intermitentes que vienen de fases anteriores: la de migraciones
  (`test_migration_downgrade_and_upgrade_again`) falló una vez en cuatro corridas con
  `tuple concurrently deleted` al borrar `samples_5m`, un choque con los jobs en segundo
  plano de Timescale; y una prueba del frontend falló una vez en cinco corridas con el
  equipo cargado, sin que alcanzara a capturar cuál. Hay que estabilizarlas.
- Telegram no tiene llave de idempotencia: si el proceso muere entre que Telegram acepta
  y se marca el aviso, ese aviso se repite una vez (aceptado en el ADR-0014).
- SES en AWS se configura en la Fase 5 (mismo notificador SMTP, ADR-0009).

Números:

- Latencia de alerta (entrada de la muestra al bus → el canal acepta el aviso), 20 caídas
  de enlace con `make bench-alerts` (commit `5dd1ada`): **p50 0.20 s, p95 0.24 s,
  máximo 0.35 s**, igual en Telegram y en correo; 40 de 40 avisos al primer intento.
  Una corrida anterior, con la suite del frontend corriendo en el mismo equipo, dio p95
  2.88 s y máximo 4.51 s: sigue bajo la meta, pero muestra que la cola depende de la carga
  de la máquina.
- Inicio de la falla → aviso enviado: p50 23.7 s, p95 28.6 s. Casi todo es detección
  (sondeo de 15 s y confirmación en dos de tres sondeos: p50 23.5 s).
- Pruebas: 352 de Python (backend 96 %, ml 97 %, total 94 %), 88 del frontend (97.7 % de
  sentencias) y 11 de integración con compose.

### 2026-12-24 — Tasas falsas tras suspender y línea base robusta

Rama `fix/tasas-tras-suspension`, sobre `feat/phase-4-alerts`. Corrige el pendiente de la
Fase 4; razones y alternativas en el ADR-0015.

Qué se hizo:

- **Agente:** el intervalo de cada tasa sale de `sysUpTime`, leído justo después de los
  contadores. Si el tiempo del equipo y el del agente difieren más de 5 s, el sondeo no
  emite tasas y los contadores empiezan de cero (dos sondeos sin tasas). Métrica nueva:
  `netsight_agent_snmp_rate_resets_total{reason}`.
- **Línea base:** cada intervalo de 15 minutos es una media recortada al 10 % por lado, y
  al menos una muestra por lado si hay tres o más.
- **Pruebas** que fallan con el código anterior y pasan con el nuevo: despertar tras 3.7
  días (también contra el simulador por SNMP real), suspensión a mitad de un sondeo, siesta
  corta, reinicio escondido tras una caída, uno y dos datos imposibles en la línea base, y
  un pico real de 3 errores/s que vuelve a salir como `above_normal`.

Diagnóstico confirmado en la base local (solo lectura):

- En los dos despertares, `sysUpTime` avanzó lo mismo que el reloj de pared en el mismo
  sondeo en que saltaron los contadores.
- Con la historia guardada, lo esperado de errores en `edge-rtr-06` pasa de 4,680/s con el
  código anterior a 10.9/s con el nuevo, y el de tráfico más alto de 1.08 Tbps a 5.5 Gbps.
  **No se borró ni se corrigió ningún dato**, y no hace falta para recuperar la línea base.

Números (`make evaluate`, antes → después; detalle en `docs/evaluation.md`):

| F1 | Prueba, Windows | Prueba, Linux | NAB, Windows | NAB, Linux |
|---|---:|---:|---:|---:|
| z-score móvil (por defecto) | 0.955 → 0.955 | 0.955 → 0.955 | 0.333 → 0.333 | 0.333 → 0.333 |
| Residuo STL | 0.833 → 0.813 | 0.833 → 0.813 | 0.038 → 0.171 | 0.038 → 0.171 |
| Isolation Forest | 0.870 → 0.888 | 0.898 → 0.876 | 0.232 → 0.189 | 0.255 → 0.172 |

- STL empeora en el set de prueba y el bosque empeora en NAB. El dueño decidió conservar el
  recorte con estos números (2026-12-30): el modelo por defecto no cambia.
- El 10 % se fijó y se versionó antes de volver a puntuar el set de prueba. Es la segunda
  vez que ese set se usa.
- Pruebas: 372 de Python (backend 96 %, ml 97 %), ruff y mypy limpios. Las de base de datos
  se corrieron en contenedores desechables, no en el stack local.

Qué falta o queda fuera:

- El stack local sigue con las imágenes anteriores: hay que reconstruirlo (`make up`) para
  que tome el arreglo. No se probó con una suspensión real de la máquina.
- **La ventana del z-score móvil no es robusta:** un dato absurdo infla su media y su
  desviación, y deja esa serie casi sin detección durante una hora. El agente ya no genera
  esos datos, pero otra causa podría. Corregirlo cambia el modelo por defecto y obliga a
  recalibrarlo.
- Las tasas falsas del 2026-12-20 y del 2026-12-24 siguen guardadas y se ven en las
  gráficas de esos días.
