# ADR-0001: Redis Streams detrás de una interfaz `MessageBus`

- **Estado:** Aceptado
- **Fecha:** 2026-12-18

## Contexto

Los recolectores producen un flujo continuo de lotes de métricas y eventos de syslog que
necesitan varios consumidores independientes: el writer de almacenamiento, el detector
en línea y el dashboard en vivo. Hace falta búfer, grupos de consumidores y reenvío de
los mensajes sin confirmar, con un tamaño que quepa en una laptop, en una Raspberry Pi
de borde y en una sola instancia t4g. Kafka da las garantías más fuertes, pero es
pesado de operar a esta escala; MQTT encaja en el borde, pero por sí solo no tiene
grupos de consumidores ni retención.

## Decisión

- Productores y consumidores dependen solo de un protocolo `MessageBus` pequeño
  (`publish`, `consume` con grupos de consumidores, `ack`, `tail` para difusión),
  definido en `netsight_common.bus`.
- La primera implementación usa **Redis Streams**: `XADD ... MAXLEN ~` para acotar la
  memoria, `XREADGROUP` + `XACK`, `XAUTOCLAIM` para recuperar los mensajes de
  consumidores caídos y un stream de mensajes muertos (dead-letter) después de N
  intentos de entrega.
- Una implementación en memoria respalda las pruebas unitarias.
- La entrega es **al menos una vez**; todos los consumidores son idempotentes.
- Los mensajes son modelos Pydantic v2 versionados (`metrics.v1`, `syslog.v1`,
  `anomalies.v1`) codificados en JSON; un mensaje lleva un lote de muestras.

## Consecuencias

- Se puede agregar Kafka o MQTT como otra implementación sin tocar a quien la usa.
- Redis es un punto único de falla en el MVP; la alta disponibilidad queda fuera de
  alcance y documentada.
- La longitud del stream está acotada, así que una caída larga de un consumidor pierde
  los datos más viejos; el retraso de cada consumidor se exporta a Prometheus para que
  se vea.
- JSON cuesta CPU; si la prueba de carga muestra que es el cuello de botella, se cambia
  el codec, no la interfaz.
