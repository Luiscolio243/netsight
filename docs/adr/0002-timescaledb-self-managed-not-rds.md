# ADR-0002: TimescaleDB autogestionado en EC2 + EBS gp3, no Amazon RDS

- **Estado:** Aceptado
- **Fecha:** 2026-12-18

## Contexto

NetSight guarda las métricas como series de tiempo y se apoya en funciones de
TimescaleDB: hypertables, compresión nativa, políticas de retención y agregados
continuos. Amazon RDS para PostgreSQL no soporta la extensión TimescaleDB, así que usar
RDS obligaría a renunciar a esas funciones o a reimplementarlas a mano (particionado,
jobs de agregación). El servicio administrado de Timescale queda fuera del presupuesto
de 30 USD/mes de un proyecto de portafolio.

## Decisión

- En local: el contenedor oficial `timescale/timescaledb` en Docker Compose.
- En AWS (Fase 5): el mismo contenedor en una instancia EC2 Graviton (t4g) con un
  volumen de datos **EBS gp3**. **Sin RDS.**
- El esquema, las hypertables, las políticas y los agregados se crean con migraciones
  de Alembic, así que la base se reproduce desde el código en cualquier entorno.

## Consecuencias

- La base se comporta igual en local y en la nube.
- Los respaldos, las actualizaciones y el monitoreo corren por nuestra cuenta: los
  snapshots de EBS (programados con Data Lifecycle Manager) y las métricas de la base en
  Prometheus son parte de la Fase 5.
- No hay failover automático; es aceptable para un entorno de demo en una sola zona de
  disponibilidad y queda documentado como limitación conocida.
