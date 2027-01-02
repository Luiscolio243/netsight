# ADR-0013: Detector en línea: un modelo entrenado, estado por serie y líneas base diarias

- **Estado:** Aceptado
- **Fecha:** 2026-12-23

## Contexto

La Fase 3 necesita que los detectores evaluados fuera de línea (`docs/evaluation.md`)
corran sobre datos en vivo con el mismo comportamiento, con una latencia de inferencia
medida y sin depender de la base de datos para puntuar muestras nuevas (ADR-0008). Había
que resolver tres preguntas: dónde se entrena el modelo, cómo se construye el estado de
cada serie y cómo se mantienen al día las líneas base.

## Decisión

- **Entrenamiento al construir la imagen.** La imagen del backend tiene una etapa
  `model` que corre `netsight-ml train`: semillas fijas, el split de entrenamiento para
  ajustar y el de validación para elegir umbrales. Escribe `bundle.joblib` (bosque,
  calibraciones de rareza, umbrales) y un `model-card.json` legible. La etapa corre en
  la arquitectura de la máquina que construye; el bundle son datos simples de
  NumPy/scikit-learn que cargan igual en arm64. No se entrena nada en tiempo de
  ejecución y no se versiona ningún archivo de modelo.
- **El mismo código fuera de línea y en línea.** `netsight_ml.online` reutiliza el
  código de features, rareza e histéresis de la evaluación, una muestra a la vez; una
  prueba comprueba que abre anomalías exactamente en las mismas muestras que el camino
  por lotes.
- **Worker `netsight-detector`**: su propio grupo de consumidores en `metrics.v1`,
  creado al final del stream (nunca reprocesa lo acumulado). En cada sondeo puntúa todas
  las series calientes del dispositivo, abre y cierra anomalías en la tabla `anomalies`
  (`source=detector`, idempotente por `source_ref`, resumen en español) y publica
  eventos `anomalies.v1` con la hora de entrada a Redis de la muestra que los disparó,
  para medir la latencia de alerta (Fase 4).
- **El modelo se elige por configuración** (`NETSIGHT_MODEL`): `zscore`, `iforest` o
  `stl`; los tres van en el bundle. El modelo por defecto es el z-score móvil (decisión
  del dueño, 2026-12-23). Le ganó al Isolation Forest, el modelo principal del plan, en
  el set de prueba congelado: F1 0.955 contra 0.870, 12 contra 38 eventos de falsa
  alarma, y marcó cada degradación mientras ocurría. El bosque sigue disponible y
  evaluado.
- **Líneas base.** Al arrancar, el worker lee tres días de historia por serie de la base
  (agregados de 5 minutos y muestras crudas del último día), ajusta las líneas base STL
  al momento *actual* y llena la ventana de features de cada serie (241 muestras). Una
  serie solo se ajusta si su historia guardada llega hasta 5 minutos antes del momento
  *actual*, así que una ventana nunca se calienta con muestras de hace horas. Las series
  sin historia suficiente se quedan *frías* (no se puntúan y se cuentan en un gauge) y
  se reintentan a los 15 s y luego con intervalos que se duplican, hasta 10 minutos: en
  un stack nuevo el detector arranca mientras el writer todavía guarda el backfill, y se
  calienta menos de un minuto después de que el writer se pone al día. Después de cada
  medianoche UTC (más 2 minutos para muestras tardías) las líneas base se reajustan
  desde la base en un hilo aparte, mientras la puntuación sigue con las anteriores.
- Las anomalías que una ejecución anterior dejó abiertas se cierran al arrancar
  (`details.closed_by = detector_restart`).
- **Una escritura que falla no se reintenta**, para no frenar la puntuación: se cuenta en
  `netsight_detector_write_errors_total`. La anomalía se guarda antes de publicar su
  evento, así que si solo falla el bus, el alerter la encuentra en la base (enmienda del
  2026-12-30 al ADR-0014). Si falla la base, esa anomalía se pierde.

## Consecuencias

- Esto precisa el ADR-0008: la base se lee al arrancar **y** una vez al día para el
  reajuste, siempre fuera del camino de puntuación. Una base lenta o caída retrasa un
  reajuste o el calentamiento de las series frías; nunca retrasa la puntuación de las
  calientes.
- Fuera de línea, la primera línea base de un split se ajusta a medianoche; en línea, la
  primera se ajusta a la hora de arranque. La componente estacional es la misma; el
  nivel de la tendencia está más fresco en línea.
- Una línea base necesita dos días de historia que cubran al menos el 80 % de su
  ventana. Después de un hueco largo en los datos (por ejemplo, una laptop suspendida
  varios días con el stack en pausa) todas las series se quedan frías hasta que se
  vuelve a juntar suficiente historia en vivo; `make clean && make up` empieza de nuevo
  con un backfill nuevo.
- Las features de ventana siguen siendo inusuales hasta 20 muestras (5 minutos) después
  de que termina una falla. Fuera de línea, esas alarmas de seguimiento caen dentro de la
  tolerancia; en línea pueden abrir una segunda anomalía corta justo después de que
  cierra la primera. La deduplicación y el cooldown de las alertas (Fase 4) tienen que
  absorberlas.
- Cualquier cambio en `ml/` vuelve a entrenar el bundle en la siguiente construcción de
  la imagen (73 s de entrenamiento en 16 núcleos, más en los runners de CI). La imagen
  del backend crece de 286 MB a 675 MB con el stack científico de Python (NumPy, SciPy,
  pandas, scikit-learn, statsmodels), después de quitar las suites de pruebas que traen.
- El modelo desplegado coincide con el evaluado cuando la imagen se construye desde el
  mismo commit. El entrenamiento no es idéntico bit a bit entre sistemas operativos: el
  Isolation Forest entrenado en Linux puntúa un poco distinto que uno entrenado en
  Windows (`docs/evaluation.md`, *Sensibilidad a la plataforma*). La model card registra
  las semillas, los splits, las versiones de las librerías y los puntajes de validación
  del bundle que realmente se distribuye.
