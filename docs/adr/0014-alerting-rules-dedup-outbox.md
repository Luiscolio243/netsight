# ADR-0014: Alertas: reglas en YAML, una alerta por serie con cooldown y avisos en la base

- **Estado:** Aceptado
- **Fecha:** 2026-12-24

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
  sin publicar las que encuentra abiertas al reiniciar).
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
  bus no se confirma y se reintenta; las alertas se retrasan, no se pierden.
- Si el tráfico se detecta un sondeo antes que el enlace, su alerta sale aparte. No pasó
  en ninguno de los 84 casos revisados en el stack local, pero el diseño no lo impide.
- Solo se agrupa el tráfico de un enlace caído. Una caída de un equipo completo todavía
  genera varias alertas (SNMP, sondas, interfaces). Agrupar por causa raíz en general,
  silenciar alertas o definir ventanas de mantenimiento quedan fuera del MVP.
