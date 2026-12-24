# ADR-0004: Hypertable `samples` angosta con un diccionario `series`

- **Estado:** Aceptado (los valores de retención y de chunk se validan en la Fase 1)
- **Fecha:** 2026-12-18

## Contexto

Los dispositivos exponen conjuntos de métricas distintos (las interfaces varían por
dispositivo, las sondas son opcionales), y el detector trabaja por serie. Una tabla
ancha (una columna por métrica) necesita cambios de esquema por cada métrica nueva y
guarda muchos NULL; una tabla totalmente genérica, con etiquetas de texto en cada fila,
desperdicia espacio y tamaño de índice.

## Decisión

- `series(id, device_id, interface_id NULL, metric, unit)` con una llave única en
  `(device_id, interface_id, metric)`.
- Hypertable `samples(ts timestamptz, series_id int, value double precision)`, con llave
  primaria `(series_id, ts)` para que los mensajes reenviados se ignoren (escrituras
  idempotentes).
- Chunks de 1 día; compresión después de 3 días (`segmentby series_id`,
  `orderby ts DESC`); retención de 30 días para los datos crudos.
- Agregados continuos `samples_5m` y `samples_1h` (avg, min, max, count), con retención
  de 180 días y 2 años; la API elige la resolución según el rango pedido.
- El writer guarda en caché los ids de `series` y crea las series que faltan la primera
  vez que las ve.

## Consecuencias

- Las métricas nuevas no necesitan migración; las filas son pequeñas y se comprimen
  bien.
- Las lecturas que necesitan varias métricas de un dispositivo hacen join con `series`;
  es aceptable a esta escala y lo cubren los índices.
