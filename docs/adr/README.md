# Registros de decisiones de arquitectura (ADR)

Registros cortos de las decisiones que dan forma a NetSight. Cada uno explica el
contexto, la decisión y sus consecuencias. Un ADR reemplazado se conserva y se marca
como tal.

| ADR | Decisión | Estado |
|---|---|---|
| [0001](0001-redis-streams-behind-messagebus.md) | Redis Streams detrás de una interfaz `MessageBus` | Aceptado |
| [0002](0002-timescaledb-self-managed-not-rds.md) | TimescaleDB autogestionado en EC2 + EBS gp3, no RDS | Aceptado |
| [0003](0003-event-level-evaluation-metric.md) | Precision/recall/F1 por evento con ventana de tolerancia | Aceptado |
| [0004](0004-narrow-samples-hypertable.md) | Hypertable `samples` angosta con un diccionario `series` | Aceptado |
| [0005](0005-single-edge-agent.md) | Un solo agente de borde con recolectores enchufables; tasas en el borde | Aceptado |
| [0006](0006-simulator-real-protocols.md) | El simulador habla protocolos reales, más un modo directo | Aceptado |
| [0007](0007-uv-workspace-monorepo.md) | Monorepo con workspace de uv y `libs/common` | Aceptado |
| [0008](0008-detection-independent-from-storage.md) | La detección no depende del camino de almacenamiento | Aceptado |
| [0009](0009-email-via-smtp-everywhere.md) | Correo por SMTP en todos los entornos (Mailpit / SES SMTP) | Aceptado |
| [0010](0010-echarts-for-time-series.md) | ECharts para las gráficas de series de tiempo | Aceptado |
| [0011](0011-defer-parquet-archival.md) | El archivo en S3/Parquet se pospone a la Fase 5 | Aceptado |
| [0012](0012-jwt-access-and-refresh-tokens.md) | Token de acceso JWT en memoria y token de refresco en una cookie HttpOnly | Aceptado |
| [0013](0013-online-detector.md) | Detector en línea: modelo entrenado al construir la imagen, estado por serie, líneas base diarias | Aceptado |
| [0014](0014-alerting-rules-dedup-outbox.md) | Alertas: reglas en YAML, una alerta por serie con cooldown, avisos en la base (outbox) | Aceptado |
| [0015](0015-device-clock-rates-trimmed-baseline.md) | Tasas con el reloj del equipo (`sysUpTime`) y línea base con media recortada | Aceptado |

Los nombres de archivo se quedan en inglés, como el código, para no romper los enlaces.
