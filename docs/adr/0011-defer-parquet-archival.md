# ADR-0011: El archivo en S3/Parquet se pospone a la Fase 5

- **Estado:** Aceptado
- **Fecha:** 2026-12-18

## Contexto

El stack incluye S3 con Parquet para el histórico, pero ninguna fase del MVP (1–4) lo
necesita, y el proyecto prioriza funciones terminadas y medidas sobre la cantidad. La
retención y los agregados continuos de TimescaleDB ya cubren las necesidades de
historia del MVP.

## Decisión

- No hay job de archivo en el MVP.
- En la Fase 5 se agrega un archivador que exporta a Parquet en S3 los chunks
  comprimidos más viejos que la retención de datos crudos (en local se puede usar un
  endpoint compatible con S3 si hace falta).

## Consecuencias

- Un servicio menos en el stack de compose del MVP.
- Las muestras crudas de más de 30 días solo están disponibles como agregados de 5
  minutos y de 1 hora hasta la Fase 5.
