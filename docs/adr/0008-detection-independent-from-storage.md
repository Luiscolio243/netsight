# ADR-0008: El camino de detección no depende del camino de almacenamiento

- **Estado:** Aceptado; precisado por el [ADR-0013](0013-online-detector.md) (el reajuste
  diario de las líneas base lee la base de datos fuera del camino de puntuación)
- **Fecha:** 2026-12-18

## Contexto

La meta de latencia de alerta es p95 < 5 s desde que una muestra entra al pipeline hasta
que se envía la notificación. Las escrituras a la base van en lotes para tener buen
throughput y se pueden frenar bajo carga, durante los jobs de compresión o mientras la
base se reinicia.

## Decisión

- El writer de almacenamiento y el detector en línea son **grupos de consumidores
  separados** sobre el mismo stream `metrics.v1`. Para puntuar muestras nuevas, el
  detector nunca espera a la base ni la vuelve a leer.
- El detector mantiene en memoria un búfer circular por serie y lo calienta desde la
  base (o desde el backfill del simulador) solo al arrancar.
- La hora de entrada al pipeline es el id de la entrada del stream de Redis (reloj del
  servidor), así que el desfase del reloj del agente no afecta la medición de latencia.

## Consecuencias

- La latencia de alerta queda acotada por bus → detector → alerter → notificador, no por
  los lotes de escritura.
- El estado del detector se pierde al reiniciar y se reconstruye a partir de la
  historia; mientras termina de calentarse, las series afectadas no se puntúan, y eso se
  registra en el log y se cuenta.
