# ADR-0014: Alertas: reglas en YAML, una alerta por serie con cooldown y avisos en la base

- **Estado:** Aceptado
- **Fecha:** 2026-12-24 (enmienda del 2026-12-30: anomalías cuyo evento se perdió)

## Contexto

El detector publica en `anomalies.v1` un evento al abrir y otro al cerrar cada anomalía
(ADR-0013). La Fase 4 convierte esos eventos en avisos por Telegram y correo con
contexto, sin spamear al operador, y con una latencia de alerta p95 < 5 s (desde que la
muestra entra al pipeline hasta que el canal acepta el aviso). Hay cuatro restricciones:

- El bus entrega **al menos una vez** (ADR-0001): un evento puede llegar dos veces, y un
  lote que falla se reintenta.
- Un enlace que va y viene (*flapping*) abre y cierra anomalías cada pocos minutos; un
  aviso por cada una sería ruido.
- Reiniciar el worker no debe perder avisos ni volver a mandar los que ya salieron.
- Los dos canales fallan de forma distinta (límite de envíos de Telegram, servidor SMTP
  caído, credenciales malas) y el operador necesita saber qué llegó y qué no.

## Decisión

- **Reglas en un archivo YAML** (`deploy/alerts/rules.yaml`, montado de solo lectura),
  validado con Pydantic al arrancar: un campo desconocido o un nombre repetido impiden
  que el worker arranque. Gana la primera regla que coincide por severidad, tipo de
  anomalía, métrica y patrón de dispositivo. Una regla sin canales descarta la anomalía
  sin crear alerta (por ejemplo, cuando la latencia *baja*); la anomalía sigue visible en
  el panel. Si los canales de la regla no están configurados, la alerta se registra sin
  avisos. El cooldown
  (15 min) y la espera de resolución (5 min) tienen valores por defecto y el cooldown se
  puede cambiar por regla. Editar reglas desde el panel queda fuera de alcance: un archivo
  en el repo se revisa y se versiona.
- **Una alerta por serie.** La llave de deduplicación es `dispositivo|interfaz|métrica`;
  un índice único parcial garantiza a lo más una alerta activa por llave. Otra anomalía en
  la misma serie mientras la alerta sigue activa se agrupa en ella (`occurrences`).
- **El tráfico de un enlace caído va con el enlace** (decisión del dueño, 2026-12-24).
  Cuando un enlace cae, el tráfico de esa interfaz cae a cero y el detector abre también
  anomalías de tráfico, en el mismo sondeo o en el siguiente: sin agruparlas, cada caída
  mandaba una alerta crítica y una o dos advertencias más por correo. Si la interfaz tiene
  activa la alerta de su enlace (o se resolvió hace menos de 5 minutos, la espera antes
  del "resuelta"), una anomalía de tráfico (`bps` o utilización, entrada o salida) de esa
  interfaz se agrega a esa alerta sin aviso. No la mantiene abierta: la alerta se resuelve
  cuando vuelve el enlace, aunque el tráfico tarde más en normalizarse. Para que el enlace
  llegue primero, el detector publica dentro de cada sondeo las transiciones del estado
  del enlace antes que las demás. Una caída de tráfico con el enlace arriba (por ejemplo,
  una falla aguas arriba) se sigue avisando como siempre; por eso no se resolvió apagando
  en las reglas los avisos de tráfico bajo. **Los errores y descartes no se agrupan:** no son consecuencia de que
  el enlace esté caído, y un pico cuando vuelve puede ser un cable u óptica dañados. La
  primera versión agrupaba cualquier métrica de la interfaz y en el benchmark dejó sin
  aviso dos picos de errores (3.1 y 3.7 por segundo, contra 0.13 y 0.40 esperados).
- **Cooldown.** Si la serie vuelve a fallar dentro de los 15 minutos después de
  resolverse, se reabre la misma alerta en vez de crear otra. La reapertura es
  silenciosa, salvo que el operador ya hubiera recibido el "resuelta": entonces recibe un
  "Volvió". Si la anomalía nueva es más grave, recibe un "Subió a" por los canales de la
  regla nueva. Pasado el cooldown, una falla nueva es una alerta nueva.
- **Espera antes del "resuelta".** El aviso de resolución espera 5 minutos y se cancela
  si la alerta se reabre mientras tanto. Con un enlace inestable, el operador recibe un
  aviso al empezar y uno al terminar de verdad, no un par por cada caída. Solo se avisa
  la resolución de alertas que sí se avisaron, y por los mismos canales.
- **Los avisos viven en la base (outbox).** El cambio de estado de la alerta y sus avisos
  pendientes (`notifications`) se escriben en la misma transacción. Después, unos
  trabajadores de entrega los toman, los mandan y los marcan. Un aviso tomado tiene un
  plazo de 60 s: si el proceso muere con él en la mano, otro lo retoma al vencer el
  plazo. Un aviso marcado como enviado no se vuelve a mandar.
- **Entrega al menos una vez.** Si el canal aceptó el aviso pero el proceso murió antes de
  marcarlo, se manda otra vez. En el correo, el `Message-ID` sale del id del aviso, así
  que el duplicado es reconocible como el mismo mensaje; la API de bots de Telegram no
  tiene llave de idempotencia y ese duplicado poco probable se acepta.
- **Reintentos.** Backoff exponencial (5 s · 2ⁿ⁻¹, hasta 10 min, con jitter) y hasta 6
  intentos. Un 429 de Telegram respeta su `retry_after`. Un error que no se arregla
  reintentando (token o chat inválidos, destinatario rechazado, autenticación SMTP) marca
  el aviso como fallido de inmediato. El estado de cada aviso por canal se ve en el panel.
- **Lo viejo no se avisa.** Un grupo de consumidores nuevo empieza al final de
  `anomalies.v1`: el primer arranque no avisa del historial. Un evento de apertura cuya
  anomalía ya terminó (el alerter se pone al día después de estar caído) queda como una
  alerta ya resuelta, sin avisos. Cada 30 s un barrido cierra las alertas cuya anomalía
  terminó hace más de 2 minutos sin que llegara su evento de cierre (el detector cierra
  sin publicar las que encuentra abiertas al reiniciar). El mismo barrido recoge las
  anomalías recientes cuyo evento de apertura se perdió (ver la enmienda).
- **Mensaje y gráfica.** En español: severidad, título, dispositivo, interfaz y métrica,
  desde cuándo, valor contra lo normal a esa hora, qué tan rara es la muestra
  ("1 de cada N muestras normales", a partir del puntaje calibrado), número de ocurrencia,
  hasta 3 líneas de syslog de los 10 minutos previos y un enlace al panel. La gráfica es
  un PNG de matplotlib con las últimas 3 horas, la misma hora del día anterior y la franja
  de la anomalía; se dibuja en un hilo aparte para no frenar el event loop. Telegram usa
  `sendPhoto` con un pie de foto de hasta 1024 caracteres (si no cabe, quita primero las
  líneas de syslog y luego datos completos); el correo lleva texto y HTML con la gráfica
  incrustada.
- **Canales simulados en local.** Mailpit para el correo (ADR-0009) y un sustituto de la
  API de bots de Telegram dentro del simulador (`/telegram`), así que `docker compose up`
  ejercita los dos canales sin credenciales. Un bot real se activa con las variables
  `TELEGRAM_*` en `.env`, que nunca entra al repo. La URL de Telegram lleva el token: el
  log de httpx queda en `WARNING` y el token se borra de los errores que se guardan.
- **Latencia medida en cada aviso.** El evento de anomalía trae la hora de entrada a Redis
  de la muestra que la abrió; la latencia de alerta es `notified_at` menos esa hora. Se
  guarda en cada aviso, se muestra en el panel, se exporta como el histograma
  `netsight_alert_latency_seconds{channel}` y se mide con `make bench-alerts`.

## Consecuencias

- Un reinicio no pierde ni repite avisos, y el operador ve qué llegó por cada canal.
- Las pruebas controlan el reloj (`now`) y cubren el cooldown, la espera de resolución,
  las reaperturas, la escalada, los reintentos y los avisos huérfanos sin esperar.
- A diferencia de la detección (ADR-0008), **las alertas sí dependen de la base**: el
  estado de deduplicación y cooldown tiene que sobrevivir a un reinicio y ser visible.
  Cada transición cuesta unas escrituras de milisegundos. Con la base caída, el lote del
  bus no se confirma y se reintenta: el aviso se retrasa. Tras cinco intentos (unos 3
  minutos) el evento pasa a mensajes muertos, que nadie vuelve a leer. Desde ahí la alerta
  depende del barrido: sale si la base vuelve antes de 1 hora desde la detección; si no,
  **se pierde** y la anomalía solo queda en el panel (ver la enmienda).
- Si el tráfico se detecta un sondeo antes que el enlace, su alerta sale aparte. No pasó
  en ninguno de los 84 casos revisados en el stack local, pero el diseño no lo impide.
- Solo se agrupa el tráfico de un enlace caído. Una caída de un equipo completo todavía
  genera varias alertas (SNMP, sondas, interfaces). Agrupar por causa raíz en general,
  silenciar alertas o definir ventanas de mantenimiento quedan fuera del MVP.

## Enmienda del 2026-12-30: anomalías cuyo evento se perdió

### Problema

El alerter solo creaba alertas a partir de los eventos de `anomalies.v1`, y un evento se
puede perder con la anomalía ya guardada en la base:

- El detector guarda la anomalía y luego publica. Si Redis rechaza la escritura (lleno o
  caído), cuenta el error y sigue; no reintenta (ADR-0013).
- Con la base caída, el evento agota sus cinco intentos y pasa a mensajes muertos.

En los dos casos la anomalía se veía en el panel, pero nadie recibía un aviso.

### Decisión

- **El barrido busca en la base lo que el bus no trajo.** Cada 30 s toma las anomalías del
  detector que no están en ninguna alerta y las pasa por el mismo camino que un evento:
  reglas, deduplicación, cooldown y agrupación con el enlace, en el orden en que se
  guardaron. Las anomalías `ground_truth` no cuentan.
- **Espera de 15 s** desde la detección, para dejar que llegue el evento. Si aun así llega
  después, se reconoce como repetido, porque una anomalía solo puede estar en una alerta.
- **Ventana de 1 hora** desde la detección (decisión del dueño, 2026-12-30). Es lo que
  evita la ráfaga de avisos atrasados al arrancar:

  | Anomalía sin alerta | Qué se hace |
  |---|---|
  | Detectada hace menos de 1 hora y sigue abierta | Se avisa |
  | Detectada hace menos de 1 hora y ya terminó | Queda como alerta resuelta, sin aviso |
  | Detectada hace más de 1 hora | Nada; sigue visible en el panel |

  Esto también vale en el primer arranque: no avisa del historial, pero sí de lo que sigue
  abierto y es reciente. Los dos tiempos se cambian con `NETSIGHT_RECOVER_GRACE_S` y
  `NETSIGHT_RECOVER_MAX_AGE_S` (0 apaga la búsqueda).
- **Una alerta que nadie recibió no silencia a la siguiente.** Una anomalía que llega ya
  terminada se registra sin aviso. Si la misma serie volvía a fallar dentro del cooldown,
  la falla nueva se agrupaba ahí y tampoco avisaba. Ahora dispara su propia alerta.
- **No se repite el "resuelta".** Una anomalía que llega ya terminada a una alerta cuyo
  "resuelta" ya salió se suma a ella sin mandar otro.

### Alternativas descartadas

- **Que el detector reintente los eventos pendientes:** se perderían al reiniciarlo, y no
  cubre los eventos que el alerter manda a mensajes muertos.
- **Guardar el evento en la base junto con la anomalía (outbox en el detector):** la tabla
  `anomalies` ya tiene todo lo que lleva el evento; otra tabla no aporta nada.

### Consecuencias

- Una alerta recuperada sale entre 15 y 45 s después de la detección, no en menos de 5 s.
  Entra en `netsight_alert_latency_seconds` como las demás, medida desde la hora de
  detección porque la de entrada a Redis no se guarda. El contador
  `netsight_alert_recovered_anomalies_total` dice cuántas hubo: si crece, se están
  perdiendo eventos.
- La base no distingue una anomalía descartada por una regla de una cuyo evento se perdió,
  así que las reglas se vuelven a aplicar a las descartadas en cada barrido durante 1 hora.
  Si se edita `rules.yaml` y se reinicia el alerter, una anomalía descartada y todavía
  abierta puede avisar con las reglas nuevas.
- Si se pierde solo el evento del enlace y llega el de su tráfico, el tráfico avisa por su
  cuenta antes de que el barrido recupere el enlace.
- Si la base está caída cuando se detecta la anomalía, no se guarda y no hay nada que
  recuperar (ADR-0013).
