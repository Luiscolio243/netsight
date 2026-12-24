# Benchmarks

## Ingesta (Fase 1, local)

`make bench-ingest` (script: [`scripts/bench_ingest.py`](../../scripts/bench_ingest.py))
mide cuántas muestras por minuto sostiene el pipeline (Redis Streams -> writer ->
TimescaleDB) en el stack local de compose, y la latencia de ingesta a cada tasa.

### Método

- **Carga:** el modo directo del simulador publica mensajes `MetricBatch` (el mismo
  formato que produce el agente de borde) a Redis: N dispositivos sintéticos, un lote por
  dispositivo por segundo, 42 muestras por lote (3 métricas del dispositivo, 4 interfaces
  x 9 métricas, 3 métricas de sondas). Los valores salen del mismo modelo de tráfico que
  el simulador, así que son únicos por timestamp: nada se descarta como duplicado.
- **Escalones:** tasas ofrecidas crecientes (por defecto de 60 mil a 2 millones de
  muestras/min), 5 s de calentamiento (creación de series, llenado de caché) que no se
  cuentan y luego una ventana medida de 60 s. Entre escalones el writer vacía lo
  acumulado. La corrida se detiene en la primera tasa que no se sostiene.
- **Medido desde el propio writer:** filas confirmadas (`netsight_writer_rows_total`) y
  el histograma de latencia `netsight_writer_ingest_latency_seconds` (desde que el
  mensaje entra a Redis, con el reloj del broker, hasta el commit de sus muestras),
  leídos antes y después de cada ventana. Los percentiles se interpolan dentro de los
  buckets del histograma, como `histogram_quantile` de Prometheus, así que son tan
  precisos como los límites de los buckets (5 ms ... 2 s).
- **Sostenido** significa, durante la ventana medida: lo confirmado es >= 95 % de lo
  ofrecido, lo que queda acumulado en el stream es <= dos rondas de publicación y la
  latencia p95 es < 2 s. Las rondas que el generador de carga no pudo publicar a tiempo
  se marcan; un escalón así mide al generador, no al pipeline, y se reporta como tal.
- **Qué no mide:** la capacidad de sondeo SNMP (el responder SNMP en Python del
  simulador no es un objetivo de carga), la latencia de red entre el agente y Redis, ni
  una instalación de varios nodos. La prueba de carga de la Fase 5 repite esto en AWS.
- Un solo proceso writer, configuración por defecto (`batch_size=500`), todo en una
  laptop con Docker Desktop (WSL 2). Los resultados dependen del hardware; cada corrida
  escribe su entorno (CPU, recursos de Docker, commit) en el reporte JSON.

### Resultados — 2026-12-20 (commit `7e52d14`)

Equipo: laptop Intel i5-1240P (16 CPU lógicas), Windows 11, Docker Desktop en WSL 2 con
16 CPU y 8 GB de RAM para los contenedores. El generador de carga corre en el mismo
equipo.

| ofrecido / min | dispositivos | confirmado / min | p50 | p95 | p99 | acumulado al final | resultado |
|---:|---:|---:|---:|---:|---:|---:|---|
| 60,480 | 24 | 62,277 | 31 ms | 48 ms | 83 ms | 0 | sostenido |
| 249,480 | 99 | 251,415 | 115 ms | 148 ms | 169 ms | 0 | sostenido |
| 498,960 | 198 | 501,133 | 234 ms | 328 ms | 466 ms | 0 | sostenido |
| 1,000,440 | 397 | 1,003,750 | 407 ms | 618 ms | 724 ms | 0 | sostenido |
| **1,499,400** | **595** | **1,507,840** | **584 ms** | **743 ms** | **914 ms** | **0** | **sostenido** |
| 2,000,880 | 794 | 1,897,647 | 6.2 s | 9.6 s | 9.9 s | 5,216 | el writer se atrasa, lo acumulado crece |

**Ingesta máxima sostenida: ~1.5 millones de muestras/min (latencia de ingesta p95 de
0.74 s)**, unas 30 veces el piso de 50,000/min. El writer se satura entre 1.5 y 2
millones de muestras/min; el generador de carga nunca se atrasó, así que el límite es el
pipeline.

Cómo leer los números:

- Lo confirmado supera un poco a lo ofrecido porque la flota simulada en vivo (10
  dispositivos, ~1,700 muestras/min) sigue corriendo durante el benchmark.
- La latencia crece con la carga incluso cuando se sostiene: un proceso writer maneja un
  lote de hasta 500 mensajes (~21,000 muestras) a la vez, así que a tasas altas los
  mensajes esperan a que termine el insert anterior. Correr varios consumidores writer
  en el mismo grupo, o usar lotes más chicos, son las palancas si las Fases 3–4
  necesitan menos latencia de ingesta a alto volumen. A la tasa real de la flota
  simulada (10 dispositivos, ~1,780 muestras/min), la latencia de ingesta en una ventana
  de 60 s fue p50 7.6 ms, p95 15 ms y p99 20 ms.
- Los dispositivos de prueba se borran al terminar (`--keep-data` los conserva).

Reporte crudo: [`ingest-latest.json`](ingest-latest.json).

## API y feed en vivo (Fase 2, local)

`make bench-api` (script: [`scripts/bench_api.py`](../../scripts/bench_api.py)) mide la
latencia de las peticiones que hace el dashboard y el retraso del feed en vivo por
WebSocket, en el stack local de compose con la flota simulada corriendo.

### Método

- **REST:** para cada petición, 10 llamadas de calentamiento y luego 200 llamadas
  secuenciales cronometradas en el cliente con una sola conexión reutilizada (como hace
  un navegador), directo al contenedor de la API (puerto 8000; no incluye el salto por el
  nginx del dashboard). Los percentiles son por rango más cercano sobre los 200 tiempos.
  Las peticiones de métricas son las de la página de un dispositivo: 10 métricas (5 de
  ellas de una interfaz) en los rangos del dashboard, con la resolución automática de la
  API (crudo ≤ 6 h, buckets de 5 minutos ≤ 7 d, por hora más allá) y sus límites de
  puntos.
- **En vivo:** un cliente WebSocket suscrito a todos los dispositivos durante 60 s. El
  *retraso en el cliente* es el tiempo desde que el lote entra a Redis (id de la entrada
  del stream, reloj del broker) hasta que llega al cliente; el *envío del servidor* es el
  histograma propio de la API `netsight_api_ws_push_latency_seconds` (entrada a Redis →
  entregado al socket), interpolado dentro de sus buckets, así que solo es tan preciso
  como los límites de los buckets.
- **Datos:** 10 dispositivos simulados, 430 series, 1.32 millones de muestras crudas que
  cubren ~2 días (backfill + en vivo), 164 anomalías sembradas. Por eso los rangos de 7 d
  y 30 d devuelven ~2 días de buckets; con un mes completo devolverían más puntos (con
  límite).
- **Qué no se mide aquí:** usuarios concurrentes (lo cubre la prueba de carga de la
  Fase 5), una caché de la base en frío, ni el tiempo de dibujo del navegador.

### Resultados — 2026-12-20 (commit `aeedc19`)

El mismo equipo que en el benchmark de ingesta (i5-1240P, Docker Desktop en WSL 2).

| Petición | Resolución | Puntos devueltos | p50 | p95 | p99 | máx. |
|---|---|---:|---:|---:|---:|---:|
| `GET /devices` (10 dispositivos, estado en vivo) | — | — | 12.1 ms | 16.9 ms | 18.1 ms | 20.1 ms |
| `GET /devices/{name}` | — | — | 12.8 ms | 14.9 ms | 16.1 ms | 20.2 ms |
| `GET /anomalies` (200 filas) | — | — | 15.1 ms | 18.6 ms | 56.4 ms | 83.5 ms |
| métricas, 1 hora | crudo | 2,692 | 24.3 ms | 30.6 ms | 63.8 ms | 66.5 ms |
| métricas, 6 horas | crudo | 5,809 | 38.5 ms | 58.9 ms | 90.0 ms | 102.4 ms |
| métricas, 24 horas | 5 min | 2,890 | 28.4 ms | 40.2 ms | 69.1 ms | 71.3 ms |
| métricas, 7 días | 5 min | 5,900 | 45.6 ms | 60.0 ms | 94.4 ms | 129.9 ms |
| métricas, 30 días | 1 hora | 500 | 18.7 ms | 26.4 ms | 34.2 ms | 40.7 ms |

| Feed en vivo (60 s, 10 dispositivos) | p50 | p95 | máx. |
|---|---:|---:|---:|
| Retraso en el cliente, entrada a Redis → cliente WebSocket (100 mensajes) | 2.1 ms | 4.4 ms | 4.7 ms |
| Envío del servidor, entrada a Redis → socket (histograma de la API) | 2.5 ms | 4.8 ms | — |

Cómo leer los números:

- Todas las peticiones del dashboard se quedan por debajo de 60 ms en p95; las más
  lentas son las que devuelven más puntos (6 h en crudo, 7 d en buckets de 5 minutos),
  así que el costo está en leer y serializar muestras, no en atender la petición.
- El feed en vivo agrega unos pocos milisegundos sobre la ingesta: el navegador ve una
  muestra casi en cuanto Redis la tiene, sin depender de la escritura en la base (sin
  contar el tiempo de dibujo del navegador).
- La prueba de integración mide el mismo retraso a través de nginx: 2–4 ms.

Reporte crudo: [`api-latest.json`](api-latest.json).

## Detección en vivo (Fase 3, local)

`make live-detection HOURS=1` (script:
[`scripts/live_detection.py`](../../scripts/live_detection.py)) compara las anomalías que
abrió el detector en vivo con el registro de fallas del simulador, con la misma
definición por evento que la evaluación fuera de línea (tolerancia de 300 s). Las fallas
que siguen en curso se listan aparte y las falsas alarmas se cuentan por
dispositivo-hora de toda la flota.

Resultado del 2026-12-24 (UTC), una hora con el Isolation Forest, antes de que el z-score
fuera el modelo por defecto: 5 de 5 fallas detectadas, 1 evento de falsa alarma (0.10
por dispositivo-hora), retraso mediano de 25 s. El análisis está en
[`docs/evaluation.md`](../evaluation.md#verificación-en-vivo-stack-de-compose).

Reporte crudo: [`live-detection.json`](live-detection.json).

## Latencia de alerta (Fase 4, local)

`make bench-alerts` (script: [`scripts/bench_alerts.py`](../../scripts/bench_alerts.py))
mide la latencia de alerta de punta a punta en el stack local, con los dos canales de
desarrollo: Mailpit (SMTP) y el sustituto de la API de bots de Telegram del simulador.

### Método

- **Carga:** 20 caídas de enlace (`link_down`, 120 s cada una) inyectadas en el
  simulador, una cada 20 s, en 20 interfaces distintas repartidas entre los 10
  dispositivos. Son fallas independientes, no una ráfaga. Se saltan las interfaces que
  tuvieron una alerta en los últimos 20 minutos, porque dentro del cooldown la anomalía
  nueva reabre la alerta anterior sin avisar (ADR-0014) y no habría nada que medir.
- **Camino completo:** el agente sondea por SNMP cada 15 s, el writer y el detector
  consumen el lote, el detector abre la anomalía (dos de tres sondeos marcados) y la
  publica en `anomalies.v1`, el alerter aplica las reglas, guarda la alerta y sus avisos,
  dibuja la gráfica y manda el aviso por cada canal de la regla (`criticas`: Telegram y
  correo).
- **Latencia de alerta** (el criterio de éxito, p95 < 5 s): desde que la muestra que
  abrió la anomalía entra a Redis (hora del broker) hasta que el canal acepta el aviso.
  Ambas marcas las guarda el propio pipeline en cada aviso
  (`notified_at − sample_ingested_at`).
- **Se reportan aparte** el tiempo de detección (inicio de la falla en el simulador →
  anomalía guardada) y el tiempo hasta el aviso (inicio de la falla → canal acepta), que
  suman el intervalo de sondeo y la confirmación del detector; no forman parte del
  criterio.
- **Qué no mide:** la red hacia Telegram o hacia un servidor SMTP real (los dos canales
  corren en el mismo equipo) ni los reintentos: un aviso que falla y se reintenta mide
  el backoff, no el pipeline, y el reporte lo cuenta aparte.

### Resultados — 2026-12-24 (commit `5dd1ada`)

Mismo equipo que la ingesta (laptop i5-1240P, Docker Desktop en WSL 2), con el stack
completo corriendo y nada más en paralelo.

| | n | p50 | p95 | máximo |
|---|---:|---:|---:|---:|
| **Latencia de alerta**, ambos canales | 40 | **0.20 s** | **0.24 s** | 0.35 s |
| Latencia de alerta, Telegram (simulado) | 20 | 0.18 s | 0.24 s | 0.29 s |
| Latencia de alerta, correo (Mailpit) | 20 | 0.20 s | 0.24 s | 0.35 s |
| Inicio de la falla → anomalía guardada | 20 | 23.5 s | 28.3 s | 29.8 s |
| Inicio de la falla → aviso enviado | 20 | 23.7 s | 28.6 s | 30.0 s |

**Latencia de alerta p95: 0.24 s**, unas 20 veces por debajo de la meta de 5 s. Las 20
fallas se avisaron por los dos canales, todos los avisos al primer intento.

Cómo leer los números:

- Casi todo el tiempo hasta el aviso es detección: el agente sondea cada 15 s y el detector
  confirma la caída en dos de tres sondeos. Desde que la anomalía existe, el aviso tarda
  décimas de segundo (reglas, escritura del estado y los avisos, gráfica y envío).
- La cola depende de la carga del equipo. En una corrida anterior, con la suite del
  frontend (vitest con cobertura) corriendo en paralelo durante las primeras fallas, la
  latencia dio p95 2.88 s y máximo 4.51 s: dentro de la meta, pero con poco margen en esas
  dos fallas. Sin esa carga, las otras 18 de esa corrida quedaron entre 0.14 y 0.56 s.
- Los canales corren en el mismo equipo. Con Telegram y un SMTP reales se suman la red y
  el tiempo de respuesta de cada servicio, que esta medición no incluye; el reintento con
  backoff solo entra si el canal falla.

Reporte crudo: [`alerts-latest.json`](alerts-latest.json).
