# ADR-0001: Redis Streams detrás de una interfaz `MessageBus`

- **Estado:** Aceptado
- **Fecha:** 2026-12-18 (enmienda del 2026-12-30: presupuesto de memoria por tema)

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
  memoria (ver la enmienda), `XREADGROUP` + `XACK`, `XAUTOCLAIM` para recuperar los mensajes de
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

## Enmienda del 2026-12-30: presupuesto de memoria por tema

### Problema

El tope era de 500,000 mensajes por stream y Redis tenía 512 MB. Un mensaje de
`metrics.v1` ocupa entre 1.2 y 2.8 kB, así que la memoria se acababa mucho antes que el
tope. Reproducido en un Redis desechable de 32 MB: rechazó escrituras con unos 22,500
mensajes y **ya no se recuperó**, por dos razones:

- El recorte lo hace el propio `XADD`, y Redis lleno rechaza `XADD`. Con todos los grupos
  al día fallaron 10 de 10 reintentos, en todos los temas, también `anomalies.v1`.
- `XGROUP CREATE` también se rechaza, aunque el grupo exista. Un consumidor que se
  reiniciaba con Redis lleno no podía arrancar para vaciar lo acumulado.

### Decisión

- **Presupuesto en bytes por tema**, no en mensajes: `metrics.v1` 320 MiB, `syslog.v1` 32,
  `inventory.v1` 8, `anomalies.v1` 8 y 4 por cada stream de mensajes muertos. Suman
  384 MiB, el 75 % de `maxmemory`. Se cambian con `BUS_BUDGET_*_MB` y
  `REDIS_MAXMEMORY_MB` en `.env`; una prueba revisa que los valores del compose quepan.
- Cada publicación mide el stream (`XLEN` y `MEMORY USAGE`, en el mismo viaje a Redis) y
  convierte el presupuesto en el `MAXLEN` de la siguiente. Si el stream se pasa más de
  5 %, se recorta en ese momento.
- **Si Redis se llena de todos modos,** el productor borra lo que todos los grupos ya
  confirmaron (`XTRIM`, que Redis lleno sí acepta) y reintenta una vez. Nunca borra ahí
  algo que un grupo no haya procesado. Si no alcanza, lanza `BusFullError`: el agente
  conserva los mensajes en su búfer y reintenta, y `netsight_bus_refused_total` los cuenta.
- Un consumidor cuyo grupo ya existe arranca aunque Redis esté lleno.
- **`redis_exporter`** vigila Redis desde fuera de los servicios que lo usan, así los
  avisos siguen funcionando con el `writer` detenido. Las reglas están en
  `deploy/prometheus/rules/redis.yml`: memoria arriba de 85 %, escrituras rechazadas, un
  consumidor que ya usó 50 % o 90 % de su margen, y falta de datos de Redis.

### Cuánto puede estar detenido el `writer`

Medido con `make bench-bus` ([detalle](../benchmarks/README.md#caída-tolerada-del-writer-local)):

| Escenario | Caída tolerada |
|---|---:|
| 10 dispositivos simulados | 41 h |
| Meta de 50,000 métricas/min | 1 h 40 min |

En un stack de compose aislado se detuvo el `writer` dos veces, una con Redis lleno y
mensajes ya procesados que borrar y otra sin nada que borrar. Al volver no quedó ningún
hueco: la separación máxima entre muestras fue la de los intervalos de sondeo (10 s y 15 s).

Pasado ese tiempo se pierde lo más viejo de `metrics.v1`; lo nuevo sigue entrando. El detector tiene
el mismo margen, y un consumidor detenido no frena a los demás.

### Alternativas descartadas

- **Un `MAXLEN` fijo más bajo.** Más simple, pero depende del tamaño de los mensajes, que
  crece con las interfaces de cada equipo: 100,000 mensajes son 140 MB con la flota
  simulada y 3.3 GB con switches de 48 puertos.
- **Recortar solo lo confirmado** (`XADD ... ACKED`, Redis 8.2). Un grupo abandonado, o el
  detector detenido, impediría recortar y terminaría por detener también al `writer`.
- **`maxmemory-policy allkeys-lru`.** Redis borraría streams completos, con sus grupos.

### Consecuencias

- La memoria de Redis se estabiliza cerca del 70 % de su máximo en vez de crecer hasta
  llenarse, porque los mensajes ya procesados se conservan mientras quepan.
- `MEMORY USAGE` reporta hasta 13 % menos de lo que un stream ocupa de verdad; por eso los
  presupuestos suman 75 % y no más.
- Un backfill de más de una semana puede rebasar el presupuesto si el `writer` no le sigue
  el paso.
- No hay Alertmanager: los avisos se ven en Prometheus (`/alerts`) y en el dashboard del
  pipeline de Grafana, no llegan por correo ni Telegram.
