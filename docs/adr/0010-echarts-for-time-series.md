# ADR-0010: ECharts para las gráficas de series de tiempo del dashboard

- **Estado:** Aceptado
- **Fecha:** 2026-12-18

## Contexto

La vista de detalle de un dispositivo muestra varias métricas en rangos que van de
minutos a meses, con los intervalos de anomalía resaltados y puntos en vivo que llegan
por WebSocket. El stack permite Recharts o ECharts.

## Decisión

Usar **Apache ECharts** a través de un envoltorio de React delgado y tipado.

## Consecuencias

- El renderizado en canvas, el muestreo de datos y el zoom integrado (`dataZoom`)
  manejan decenas de miles de puntos por gráfica; `markArea` dibuja los intervalos de
  anomalía.
- El bundle es más grande que con Recharts; se mitiga importando solo los módulos de
  ECharts que se usan.
- Es menos idiomático en React que Recharts; el envoltorio aísla la API imperativa y lo
  cubren pruebas con Vitest.
