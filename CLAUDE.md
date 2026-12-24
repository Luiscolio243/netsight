# NetSight — Instrucciones del proyecto

## Rol y objetivo

Actúa como ingeniero senior de software/DevOps. Vamos a construir desde cero, en este repo, **NetSight**: una plataforma de monitoreo de red con detección de anomalías (AIOps), desplegable en AWS.

Es un proyecto de portafolio para mi CV (ingeniero de software recién egresado, con interés en redes, IA y nube). Prioriza calidad, pruebas, documentación y métricas honestas sobre cantidad de features. Un proyecto terminado y bien medido vale más que uno ambicioso a medias.

## Qué debe hacer el sistema

1. Recolectar métricas y logs de dispositivos de red: SNMP (tráfico de interfaces, CPU, memoria, uptime), syslog y latencia/pérdida de paquetes por ping/TCP.
2. Enviar los datos a un pipeline de ingesta y guardarlos como series de tiempo.
3. Detectar anomalías con ML: picos de tráfico, caídas intermitentes de enlace y degradación de equipos.
4. Mandar alertas (Telegram y correo) con contexto: qué métrica, desde cuándo, qué tan anómala y una gráfica.
5. Mostrar un dashboard web en tiempo real con el estado de los dispositivos, sus métricas y las anomalías.

## Alcance: MVP primero

- **MVP (obligatorio):** Fases 1–4, `docker compose up` funcionando con datos simulados, y la documentación básica de la Fase 6.
- **Extensiones (solo cuando el MVP esté cerrado y yo lo confirme):** autoencoder LSTM (Fase 3b) y despliegue completo en AWS (Fase 5).

No adelantes trabajo de las extensiones mientras el MVP no esté terminado.

## Stack

Respétalo salvo que haya una razón fuerte. Si propones cambiar algo, pregúntame primero.

- **Recolectores:** Python 3.12 con asyncio (pysnmp, o net-snmp vía subprocess). Corren en Docker y en Raspberry Pi (ARM64).
- **Ingesta:** Redis Streams detrás de una interfaz abstracta (`MessageBus` o similar) para poder cambiar a Kafka/MQTT sin tocar productores ni consumidores.
- **Almacenamiento:** PostgreSQL + TimescaleDB para series de tiempo; S3 con Parquet para el histórico.
  - Importante: Amazon RDS no soporta la extensión TimescaleDB. En AWS, Timescale va autogestionado en EC2 con volumen EBS gp3 (contenedor oficial `timescale/timescaledb`). No uses RDS para esto. Documenta la decisión en un ADR.
- **Backend:** FastAPI, SQLAlchemy 2, Alembic, Pydantic v2, autenticación JWT, WebSocket para tiempo real.
- **ML:** scikit-learn, pandas y numpy. PyTorch solo para el autoencoder LSTM (extensión), en su versión CPU-only y en una imagen separada. La inferencia nunca corre en la Raspberry Pi.
- **Frontend:** React + TypeScript + Vite, Recharts o ECharts, TanStack Query.
- **Infra:** Docker Compose para desarrollo local; Terraform para AWS (VPC, EC2/ECS, S3, CloudWatch, Secrets Manager, IAM con mínimo privilegio).
- **CI/CD:** GitHub Actions: lint, tests, build de imágenes multi-arquitectura (amd64 + arm64) con `docker buildx`, `terraform fmt/validate/plan`.
- **Observabilidad del propio sistema:** Prometheus + Grafana, logs estructurados en JSON.

## Estructura del repo (monorepo)

```
netsight/
  collectors/        # agentes recolectores (SNMP, syslog, ping)
  backend/           # API FastAPI + workers de ingesta y detección
  ml/                # entrenamiento, evaluación, notebooks, datasets sintéticos
  frontend/          # dashboard React
  infra/terraform/   # IaC para AWS
  deploy/            # docker-compose, configs de Prometheus/Grafana
  docs/              # arquitectura, ADRs, evaluación, PROGRESS.md
  .github/workflows/
  CLAUDE.md          # este archivo
  README.md
```

## Fases

Trabaja una fase a la vez. Al terminar cada una, detente y muéstrame el resumen antes de seguir.

### Fase 0 – Entorno y plan

- Revisa que el entorno tenga Docker (con buildx), Python 3.12, Node LTS y Terraform. Reporta lo que falte y no lo instales sin preguntarme.
- Propón la arquitectura (diagrama Mermaid), las decisiones clave y la estructura inicial del repo.
- Crea `docs/PROGRESS.md`.
- Espera mi confirmación antes de generar código.

### Fase 1 – Ingesta (recolectores + pipeline)

- Recolectores configurables por YAML: lista de dispositivos, SNMP v2c/v3 e intervalos.
- Worker que consume del stream y escribe en TimescaleDB: hypertables, políticas de retención y agregados continuos.
- Simulador de dispositivos para desarrollar sin hardware: tráfico con patrón diario, ruido y fallas inyectables (caída de enlace, saturación, pérdida de paquetes, flapping, degradación gradual).
- Syslog: listener UDP básico con parseo y almacenamiento. La detección de anomalías se enfoca en métricas; syslog solo aporta contexto a las alertas.
- Pruebas unitarias y una prueba de integración con docker compose.

### Fase 2 – API y dashboard

- Modelos: devices, metrics, anomalies, alerts, users.
- Endpoints REST (con paginación y filtros) y WebSocket para métricas en vivo.
- Frontend: login, vista general de dispositivos, detalle con gráficas y línea de tiempo de anomalías.
- Pruebas del frontend con vitest.

### Fase 3 – Detección de anomalías

- Línea base: z-score móvil y descomposición STL.
- Modelo principal: Isolation Forest sobre ventanas de features (media, desviación, tasa de cambio, componente estacional).
- (Extensión, Fase 3b) Autoencoder LSTM.
- Generador de fallas sintéticas etiquetadas. Los sets de entrenamiento y de prueba deben usar semillas y parámetros distintos (amplitudes, duraciones y horarios de falla), para que el modelo no se evalúe sobre el mismo patrón con el que se ajustó.
- Evaluación externa: evalúa también contra el NAB (Numenta Anomaly Benchmark), que es público. Reporta su resultado aunque sea más bajo que en el set sintético.
- Métricas: precision, recall y F1 por evento, con ventana de tolerancia explícita (no punto por punto), más el tiempo de detección (desde el inicio de la falla hasta que se marca la anomalía). Documenta la definición exacta.
- Guarda resultados reproducibles (semillas fijas y un script `make evaluate`) en `docs/evaluation.md`, con gráficas y una tabla comparativa por modelo.
- Servicio de inferencia en línea integrado al pipeline, con latencia de inferencia medida.

### Fase 4 – Alertas

- Motor de reglas con deduplicación y enfriamiento (cooldown) para no spamear.
- Notificaciones por bot de Telegram y por correo (SMTP en local, SES en AWS), con mensaje contextual y gráfica adjunta.
- Mide la latencia de alerta (ver definición en Criterios de éxito).

### Fase 5 – Nube y calidad (extensión)

- Terraform modular, con estado remoto en S3 y locking.
- Presupuesto máximo: 30 USD/mes. Sin NAT Gateway; instancias Graviton (t4g); un solo AZ en la variante económica.
- Dos variantes documentadas:
  - Económica: un EC2 t4g con docker compose.
  - "Producción": ECS para los servicios sin estado y EC2 con EBS para Timescale.
- El entorno debe poder levantarse y destruirse por completo con un comando (`make up-aws` / `make down-aws`), para prenderlo solo en demos.
- Pipeline CI/CD que construye y publica imágenes en ECR y despliega.
- Prueba de carga (k6 o Locust): encuentra el máximo de métricas/minuto sostenido sin degradación y reporta la latencia p95 de ingesta y de alerta.
- Documenta el costo mensual estimado de cada variante.

### Fase 6 – Documentación

- README en español: diagrama de arquitectura (Mermaid), cómo correrlo en local con un comando, demo y resultados medibles (incluido el resultado en NAB).
- ADRs cortos para las decisiones importantes (Redis Streams, Timescale fuera de RDS, métrica por evento, etc.).
- Guion de un video demo de 3 minutos.

## Reglas de trabajo

- **Idioma:** el código, los comentarios, los docstrings, los nombres y los logs van en inglés. La documentación (README, `docs/`, ADRs, `PROGRESS.md`), la descripción del repo en GitHub y los mensajes de commit van en español (los tipos de Conventional Commits, como `feat:` o `fix:`, se quedan igual). Todo lo que lee el operador (dashboard, resúmenes de anomalías, alertas) va en español. Conmigo hablas en español. (Decisión del 2026-12-23; el historial ya publicado no se reescribe.)
- Antes de escribir código de cada fase, dame un plan corto y espera mi confirmación.
- Código tipado (mypy o pyright estricto, TypeScript `strict`), lint con ruff y eslint, formateo automático y pre-commit.
- Pruebas desde el inicio (pytest, vitest). Cobertura mínima del 70% en `backend/` y `ml/`, verificada en CI.
- Nada de secretos en el repo: usa `.env.example` y Secrets Manager en AWS.
- Commits pequeños con Conventional Commits; uno o varios por fase.
- Si algo es ambiguo o requiere una decisión mía (cuentas, credenciales, costos de AWS, dispositivos reales), pregúntame en vez de asumir.
- Nunca ejecutes `terraform apply` ni crees recursos en AWS sin mi confirmación explícita en ese momento.
- **Continuidad entre sesiones:** al cerrar cada fase (o al terminar una sesión), actualiza `docs/PROGRESS.md` con lo hecho, las decisiones tomadas, lo pendiente y los números obtenidos. Al iniciar una sesión, lee primero `CLAUDE.md` y `docs/PROGRESS.md`.
- Al terminar cada fase, dame: qué se hizo, cómo probarlo, qué falta y los números medibles obtenidos.

## Criterios de éxito

- `docker compose up` levanta todo en local con datos simulados.
- Comparación reproducible entre modelos con F1 por evento. Meta: F1 ≥ 0.85 en el set sintético de prueba (con semillas y parámetros distintos al de entrenamiento), más el resultado en NAB reportado con honestidad, sea cual sea.
- Latencia de alerta p95 < 5 s, medida desde que la muestra anómala entra al pipeline hasta que se envía la notificación. El tiempo de detección (desde el inicio real de la falla) se reporta aparte.
- Máximo de ingesta sostenida medido y reportado en la prueba de carga (piso mínimo: 50,000 métricas/minuto).
- Infraestructura reproducible con Terraform y despliegue automático por CI/CD (extensión), dentro del presupuesto definido.
