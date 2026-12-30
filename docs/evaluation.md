# Evaluación de los detectores

Qué tan bien encuentran los detectores de anomalías las fallas que deben encontrar,
medido por **evento** (una falla), no por muestra. Todo lo de abajo se reproduce con un
solo comando:

```bash
make evaluate   # ~10 min en 16 núcleos: entrena, ajusta, puntúa el test una vez y corre NAB
```

Regenera los datasets con semillas fijas, entrena los modelos, elige los umbrales en el
set de validación, puntúa el set de prueba, descarga NAB en un commit fijo (con
verificación SHA-256), mide la latencia de inferencia en línea y reescribe el bloque de
resultados de este archivo, además de `docs/evaluation/results.json` y las gráficas. Las
mismas semillas, versiones de librerías y plataforma dan los mismos números; entre
sistemas operativos se mueve la fila del Isolation Forest (ver *Sensibilidad a la
plataforma* abajo).

## Resultados

<!-- results:start -->

_Generado por `make evaluate` el 2026-12-24 (UTC); tolerancia 300 s, agrupación de falsas alarmas 300 s._

### Set sintético de prueba

127 fallas en 10 dispositivos durante 7.0 días (otras semillas, otra flota, fallas más débiles, otras duraciones, inicios en hora pico).

| Detector | Umbral (rareza) | Precision | Recall | **F1** | F1 sin caídas de enlace | Falsas alarmas / dispositivo-día | Retraso mediana | Retraso p95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| z-score móvil | 5.3 | 0.914 | 1.000 | **0.955** | 0.941 | 0.17 | 26 s | 2.1 min |
| Residuo STL | 4.5 | 0.840 | 0.787 | **0.813** | 0.747 | 0.27 | 30 s | 6.4 min |
| Isolation Forest | 5.3 | 0.799 | 1.000 | **0.888** | 0.856 | 0.46 | 28 s | 72.5 min |

Recall por tipo de falla (detectadas / fallas):

| Detector | Caída de enlace | Enlace intermitente | Saturación | Pérdida de paquetes | Degradación |
|---|---:|---:|---:|---:|---:|
| z-score móvil | 32/32 | 23/23 | 24/24 | 26/26 | 22/22 |
| Residuo STL | 32/32 | 21/23 | 19/24 | 25/26 | 3/22 |
| Isolation Forest | 32/32 | 23/23 | 24/24 | 26/26 | 22/22 |

De esas, las que se detectaron por primera vez **después de que la falla había terminado** (dentro de la tolerancia de 300 s; en una degradación suele ser la vuelta a lo normal):

| Detector | Caída de enlace | Enlace intermitente | Saturación | Pérdida de paquetes | Degradación |
|---|---:|---:|---:|---:|---:|
| z-score móvil | 0/32 | 0/23 | 0/24 | 0/26 | 0/22 |
| Residuo STL | 0/32 | 0/21 | 0/19 | 0/25 | 0/3 |
| Isolation Forest | 0/32 | 0/23 | 0/24 | 0/26 | 3/22 |

Set de validación (aquí se eligieron los umbrales): z-score móvil F1 0.974, Residuo STL F1 0.886, Isolation Forest F1 0.941.

### NAB (externo)

Se puntúan 99 de 116 ventanas etiquetadas en 58 series (las demás empiezan antes de que los detectores hayan aprendido lo suficiente).

| Detector | Precision | Recall | **F1** | Eventos de falsa alarma | Retraso mediana |
|---|---:|---:|---:|---:|---:|
| z-score móvil (calibración sintética) | 0.284 | 0.404 | **0.333** | 101 | 792.5 min |
| Residuo STL (calibración sintética) | 0.293 | 0.121 | **0.171** | 29 | 972.5 min |
| Isolation Forest (modelo sintético) | 0.112 | 0.606 | **0.189** | 475 | 795.0 min |
| Isolation Forest (ajustado en cada serie de NAB) | 0.073 | 0.495 | **0.127** | 622 | 425.0 min |

### Latencia de inferencia

Features y scores del Isolation Forest para un sondeo de un dispositivo (22 series), un solo hilo, 400 sondeos: p50 7.0 ms, p95 10.2 ms.

<!-- results:end -->

![F1 contra el umbral de rareza en el set de validación](evaluation/threshold-curves.png)

![Recall por tipo de falla en el set de prueba](evaluation/recall-by-kind.png)

![Retraso de detección en el set de prueba](evaluation/delays.png)

![Una degradación del set de prueba contra su línea base](evaluation/example-degradation.png)

## Cómo leer los resultados

_El set de prueba se ha puntuado con dos versiones del sistema. La primera (2026-12-23)
fue la única corrida del protocolo congelado, y repetirla en la misma máquina reprodujo
todos los números. La segunda (2026-12-24) siguió a un cambio en la línea base (ADR-0015),
hecho para resistir datos imposibles y no para subir el F1. El recorte se fijó y se versionó
antes de volver a puntuar, y no se ajustó después. Los números de arriba son de la segunda;
el antes y el después están en *Cambio de la línea base*._

* **Se cumple la meta, pero no con el mejor detector.** El Isolation Forest llega a un F1
  de 0.888 en el set de prueba (meta ≥ 0.85). La línea base de z-score móvil es mejor en
  todas las medidas. Los dos encuentran las 127 fallas, pero el bosque levanta 32 eventos
  de falsa alarma contra 12, y su retraso p95 es mucho mayor. La mayoría de estas fallas
  son cambios de nivel claros, y una hora de estadísticas móviles basta para
  encontrarlas. Aquí las nueve features del bosque no compraron recall extra; costaron
  precision, sobre todo en horas pico. Por eso el detector en línea usa el z-score por
  defecto; `NETSIGHT_MODEL=iforest` lo cambia.
* **Brecha entre validación y prueba.** El F1 baja de 0.974 / 0.886 / 0.941 (z-score /
  STL / bosque) en validación a 0.955 / 0.813 / 0.888 en el set de prueba. Las fallas de
  prueba son más débiles, el doble de frecuentes y todas en horas pico, así que es la
  dirección esperada.
* **Las degradaciones son el caso difícil.** STL detecta 3 de 22. El z-score marca las 22
  mientras están ocurriendo. El bosque también cuenta 22, pero 3 se marcaron por primera
  vez solo después de que la falla había terminado, cuando la métrica volvió a lo
  normal. Eso cae dentro de la tolerancia de 300 s, así que la métrica lo cuenta, pero a
  un operador se le habría avisado al final del incidente. Las rampas lentas también son la
  razón de que el retraso p95 del bosque sea de 73 minutos.
* **La línea base diaria aprende los incidentes de ayer.** El ejemplo de arriba es la
  primera degradación puntuada del set de prueba, elegida con esa regla fija. Su línea
  *esperada* sube junto con la falla porque el mismo switch tuvo una degradación de 144
  minutos casi a la misma hora el día anterior (15:41 contra 15:45 UTC). La componente
  estacional de STL, ajustada con tres días, absorbió la falla de ese día como parte del
  ciclo diario; en esa CPU, el bosque ya no abre ninguna anomalía (la falla cuenta como
  detectada por otra métrica del equipo). Recortar cada intervalo no lo evita: una falla de
  dos horas llena intervalos completos. Con cuatro fallas por dispositivo-día, todas entre
  las 08:00 y las 20:00, esos traslapes son comunes en el set de prueba. Esto afecta sobre
  todo a STL, y al bosque a través de su feature `z_now`.
* **NAB da mucho más bajo**, como se esperaba: z-score 0.333, Isolation Forest 0.189, STL
  0.171, y 0.127 para un bosque ajustado en cada serie de NAB. Las series de NAB no son
  métricas de red, muchas no tienen ciclo diario y los umbrales se calibraron con datos
  sintéticos. Los retrasos se miden desde el inicio de cada ventana de NAB. Las ventanas
  de NAB están centradas en el punto etiquetado y abarcan el 10 % de la serie repartido
  entre sus anomalías, así que las horas de "retraso" reflejan sobre todo el ancho de la
  ventana, no lentitud.

* **Sensibilidad a la plataforma.** El bloque de resultados se generó en Windows 11
  (x86_64). El mismo commit, corrido en un contenedor Linux
  (`python:3.12.16-slim-trixie`, la base de las imágenes de los servicios), da:

  | | Windows (bloque de arriba) | Linux (imágenes de los servicios) |
  |---|---:|---:|
  | z-score móvil, F1 de prueba / F1 en NAB | 0.955 / 0.333 | 0.955 / 0.333 |
  | Residuo STL, F1 de prueba / F1 en NAB | 0.813 / 0.171 | 0.813 / 0.171 |
  | Isolation Forest, F1 de validación | 0.941 | 0.936 |
  | Isolation Forest, F1 de prueba (P / R) | 0.888 (0.799 / 1.000) | 0.876 (0.779 / 1.000) |
  | Isolation Forest, eventos de falsa alarma | 32 | 36 |
  | Isolation Forest, degradaciones marcadas solo después del final | 3 / 22 | 6 / 22 |
  | Isolation Forest, retraso p95 | 73 min | 87 min |
  | Isolation Forest, F1 en NAB | 0.189 | 0.172 |

  Los umbrales son los mismos. Las librerías numéricas de las plataformas difieren en
  los últimos dígitos (los ajustes de STL usan LAPACK), lo que cambia un poco las
  features con las que se entrena el bosque. El bosque es sensible a eso; las dos líneas
  base no. El F1 de prueba del bosque debe leerse como algo entre 0.87 y 0.90, no como un
  número exacto. El bundle de la imagen del backend se entrena en Linux, así que la
  columna de Linux describe el modelo desplegado; su `model-card.json` registra los
  puntajes de validación en Linux. Los resultados de Linux están en
  `docs/evaluation/results-linux.json`.

### Cambio de la línea base (ADR-0015)

Cada intervalo de 15 minutos de la línea base pasó de ser un promedio a ser una media
recortada, para que un dato imposible no la mueva. F1 antes → después:

| Detector | Prueba, Windows | Prueba, Linux | NAB, Windows | NAB, Linux |
|---|---:|---:|---:|---:|
| z-score móvil (por defecto) | 0.955 → 0.955 | 0.955 → 0.955 | 0.333 → 0.333 | 0.333 → 0.333 |
| Residuo STL | 0.833 → 0.813 | 0.833 → 0.813 | 0.038 → 0.171 | 0.038 → 0.171 |
| Isolation Forest | 0.870 → 0.888 | 0.898 → 0.876 | 0.232 → 0.189 | 0.255 → 0.172 |

* **El z-score no cambia**, porque compara contra la hora anterior y no usa la línea base.
  En línea, la línea base decide su valor "esperado" y si una anomalía está por encima o por
  debajo de lo normal.
* **STL empeora en el set de prueba.** Su umbral, elegido en validación, bajó de 5.2 a 4.5:
  detecta 100 fallas en vez de 97, pero levanta 19 eventos de falsa alarma en vez de 9. En
  NAB mejora (12 ventanas detectadas en vez de 2).
* **El bosque no muestra un cambio claro en el set de prueba:** sube en Windows y baja en
  Linux, dentro de la diferencia que ya había entre plataformas. **En NAB empeora en las
  dos** (de 350 a 475 eventos de falsa alarma en Windows, de 291 a 540 en Linux).
* El dueño decidió conservar el recorte con estos números a la vista (2026-12-30).

Lo que no se hizo (cada cosa necesitaría un split de prueba nuevo, con semillas nuevas,
para medirse con honestidad): dejar fuera del siguiente reajuste de la línea base las
muestras de las anomalías que abrió el detector; construir el perfil estacional con una
mediana entre días en vez del último periodo de STL; modelar explícitamente las rampas
lentas (una feature de tendencia de horas, no de 5 minutos).

## Protocolo

El protocolo y la configuración de esta sección se fijaron y se versionaron **antes** de
puntuar el set de prueba por primera vez, y esa versión se puntuó una sola vez. El único
cambio posterior es la media recortada de la línea base (ADR-0015), con la que el set de
prueba se puntuó por segunda vez.

### Datos sintéticos

Tres splits generados por `ml/src/netsight_ml/datasets.py` con el mismo modelo de
dispositivo que el simulador (`netsight_common.synth`), medidos como los mide el agente
en vivo: SNMP cada 15 s (estado del enlace, tráfico, tasas de error y de descarte a
partir de contadores enteros, CPU como el promedio de dos cargas enteras por núcleo,
memoria en KB enteros) y una corrida de sondas cada 10 s (cinco ecos, cada uno perdido
con la probabilidad de pérdida del modelo y retrasado `max(0, rtt + N(0, jitter))`).
Cada split son 10 dispositivos (routers con interfaces de 10 Gb/s y switches de
1 Gb/s), 250 series en total.

| Split | Semilla de fallas | Semilla de flota | Periodo | Fallas por dispositivo-día | Magnitud | Horas de inicio (UTC) | Fallas puntuadas |
|---|---:|---:|---|---:|---|---|---:|
| entrenamiento | 1001 | 11 | 2026-01-05, 2 + 7 días | 2 | 0.5–1.0 | 0–24 | 130 |
| validación | 2002 | 12 | 2026-02-02, 2 + 5 días | 2 | 0.5–1.0 | 0–24 | 95 |
| prueba | 3003 | 13 | 2026-03-02, 2 + 7 días | 4 | **0.3–0.9** | **8–20** | 127 |

Duración de las fallas (segundos):

| Tipo | entrenamiento, validación | prueba |
|---|---|---|
| caída de enlace | 120–900 | 60–1200 |
| flapping | 180–900 | 120–1200 |
| saturación | 300–1800 | 180–2400 |
| pérdida de paquetes | 180–900 | 120–1200 |
| degradación (rampa gradual) | 1800–7200 | 1200–9000 |

Los primeros dos días de cada split son de calentamiento (las líneas base necesitan dos
días de historia) y no se puntúan. El set de prueba se distingue de los otros en
semillas, flota, tasa de fallas, fuerza de las fallas (más débiles), duraciones (más
cortas y más largas) y horas de inicio (solo horas pico). Comparte el *modelo* de
fallas, que escribieron los mismos autores de los detectores; NAB es la revisión externa
de eso.

Fallas del set de prueba por tipo: caída de enlace 32, flapping 23, pérdida de paquetes
26, saturación 24, degradación 22.

### Métrica

Precision, recall y F1 por evento (ADR-0003), exactamente como están implementados en
`ml/src/netsight_ml/evaluation.py`:

* Una **detección** es una anomalía que un detector abre en una serie en `opened_at`.
* Una falla `[inicio, fin)` está **detectada** cuando alguna detección se abre dentro de
  `[inicio, fin + 300 s]` en una serie que la falla afecta: el mismo dispositivo, la
  misma interfaz en las fallas de interfaz y una métrica que la falla altera (por
  ejemplo, el tráfico y el estado del enlace en una caída de enlace). Su **retraso** es
  el primer `opened_at` de esos menos `inicio`.
* Solo cuentan las fallas que empiezan en el periodo puntuado. Las detecciones dentro de
  la ventana de una falla que empezó durante el calentamiento se ignoran.
* Cualquier otra detección es una falsa alarma. Por dispositivo, las falsas alarmas se
  agrupan en orden de tiempo: un **evento de falso positivo** empieza en una falsa alarma
  y absorbe cada falsa alarma posterior que se abre menos de 300 s después de la primera
  (los grupos no se encadenan).
* precision = detectadas / (detectadas + eventos de falso positivo); recall = detectadas
  / fallas; F1 = su media armónica. También se reportan: el F1 sin las caídas de enlace
  (el tipo más fácil), el recall por tipo, la mediana y el p95 del retraso, y los eventos
  de falso positivo por dispositivo-día.

### Detectores

Los tres puntúan cada muestra, convierten el puntaje en una **rareza** y alarman cuando
la rareza supera un umbral R elegido en el set de validación.

* **z-score móvil** (línea base): `|x − media| / desviación` sobre las 240 muestras
  anteriores (una hora de SNMP), sin estacionalidad.
* **Residuo STL** (línea base): una línea base diaria por serie, reajustada en cada
  medianoche UTC con los tres días anteriores: medias recortadas en bins de 15 minutos
  (sin el 10 % más alto ni el 10 % más bajo de cada bin, y al menos una muestra por lado
  si hay tres o más; ADR-0015), STL robusto con periodo de un día; valor esperado = último
  nivel de la tendencia + el
  último día de la componente estacional; escala = MAD de los residuos crudos del último
  día. Puntaje `|x − esperado| / escala`.
* **Isolation Forest** (modelo principal): un bosque (100 árboles, 256 muestras por
  árbol, semilla 7) sobre nueve features de ventana por muestra, cada una normalizada por
  la línea base de su serie: `z_now` (el residuo STL), `z_short` y `z_long` (su promedio
  sobre 4 y 20 muestras), `volatility` (desviación sobre 20 muestras), `change` (cambio de
  nivel en 20 muestras), `exceed` (proporción de las últimas 20 muestras con `|z| > 3`),
  `flips` (proporción de los últimos 20 pasos mayores a 3 escalas: cambios de estado),
  `z_roll` (el z-score móvil) y `season` (posición en el ciclo diario). Se ajusta con
  2,000 muestras de entrenamiento **sin etiquetar** elegidas al azar por serie. Puntaje:
  `−score_samples`.

**Rareza** = `−log10 P[puntaje ≥ s]`, con P medida, por detector y por métrica, sobre
hasta 20,000 muestras *normales* de entrenamiento elegidas al azar por serie (fuera de
las fallas etiquetadas y de los 10 minutos posteriores a cada una). Una rareza de 5
significa "una de cada 100,000 muestras normales puntúa así de alto"; así, un solo umbral
por detector significa lo mismo para todas las métricas.

**Alarmas**: una anomalía se abre en una muestra marcada cuando una de las dos muestras
anteriores también estaba marcada (dos de las últimas tres), y se cierra después de
cuatro muestras seguidas sin marcar. Un pico aislado no abre nada; un enlace que hace
flapping más rápido que el intervalo de sondeo (muestras alternadas) sí abre una
anomalía.

**Umbrales**: para cada detector, el R en `0.5, 0.6, …` que maximiza el F1 por evento en
el set de validación (en empates, el R más alto, con menos alarmas).

### Cambios de diseño hechos sobre el set de validación

El set de prueba no tuvo nada que ver en estos cambios. F1 de validación (z-score / STL /
Isolation Forest):

1. Primera versión: bosques y calibraciones con todas las muestras de entrenamiento, una
   calibración por familia de métricas y una anomalía que se abre con dos marcas
   seguidas: 0.874 / 0.660 / 0.782.
2. Calibraciones solo con muestras normales (y el bosque también): 0.941 / 0.675 /
   0.300. El bosque ajustado solo con datos normales se derrumbó: las ventanas de estado
   del enlace y de pérdida son constantes en operación normal, así que sus árboles no
   podían partir por ellas.
3. El bosque de vuelta con muestras sin etiquetar, tomadas al azar en toda la serie (la
   primera versión había tomado las más tempranas), calibración por *métrica* (las tasas
   de error y de descarte tienen colas muy distintas) y la regla de apertura de dos de
   tres (un flapping de ~30 s, muestreado cada 15 s, alterna y nunca daba dos marcas
   seguidas): 0.974 / 0.880 / 0.921.
4. Un solo bosque compartido por todas las familias de métricas en vez de uno por
   familia: el mismo F1 (0.921), recall de caídas de enlace de 9/15 → 15/15, retraso
   mediano de 122 s → 31 s. Los bosques por familia casi nunca contenían una fila de
   falla, así que no podían partir por el residuo de las series constantes.
5. Las últimas dos features del plan, `flips` y `z_roll`: Isolation Forest 0.936.

Configuración congelada (F1 de validación): **z-score R = 5.3 (0.974), STL R = 5.2
(0.880), Isolation Forest R = 5.3 (0.936)**. Con la línea base recortada del ADR-0015, el
mismo procedimiento elige **z-score R = 5.3 (0.974), STL R = 4.5 (0.886), Isolation Forest
R = 5.3 (0.941)**.

### NAB (externo)

El [Numenta Anomaly Benchmark](https://github.com/numenta/NAB) (licencia MIT), commit
`ea702d75cc2258d9d7dd35ca8e5e2539d71f3140`: 58 series reales y artificiales y 116
ventanas de anomalía etiquetadas. `make evaluate` descarga los archivos en
`ml/.cache/nab/` y los verifica contra `ml/src/netsight_ml/nab_manifest.json`; no se
guardan en este repositorio. Ninguna etiqueta de NAB se usa para ajustar ni afinar nada.

* La misma métrica por evento: una ventana está detectada cuando se abre una anomalía
  dentro de ella (sin tolerancia extra, las ventanas de NAB ya incluyen holgura); las
  falsas alarmas se agrupan por serie, separadas 20 intervalos de muestreo.
* La puntuación empieza después del periodo de prueba de NAB (15 % de la serie, máximo
  750 muestras) y una vez que el detector aprendió: dos días de historia para la línea
  base y luego un día (al menos 288 muestras) para el bosque por serie. Las ventanas que
  empiezan antes se dejan fuera para todos los detectores; los resultados dicen cuántas
  quedan.
* Filas: los tres detectores exactamente como se entrenaron con los datos sintéticos
  (calibración combinada, umbrales sintéticos), más un Isolation Forest ajustado solo con
  cada serie de NAB, que alarma por encima del puntaje más alto que vio mientras
  aprendía.
* Esto no es el puntaje oficial de NAB (que pondera las detecciones tempranas y usa
  perfiles de aplicación); solo el F1 por evento y el retraso con las ventanas de NAB.

## Verificación en vivo (stack de compose)

Una hora del stack corriendo con el Isolation Forest (10 dispositivos simulados, el
bundle entrenado en la imagen Linux; medido antes de que el z-score fuera el modelo por
defecto), comparada con el registro de fallas del simulador con la misma definición
(`make live-detection`, `docs/benchmarks/live-detection.json`). El periodo incluye 4
caídas de enlace cortas inyectadas por las pruebas de integración.

| Fallas terminadas en la hora | Detectadas | Eventos de falsa alarma | Por dispositivo-hora | Retraso mediana / máx. |
|---:|---:|---:|---:|---:|
| 5 (4 caídas de enlace inyectadas, 1 flapping) | 5 | 1 | 0.10 | 25 s / 147 s |

* La falsa alarma fue "jitter por debajo de lo normal" en un router cuya línea base
  diaria había aprendido una saturación del día anterior en el mismo minuto (05:20 UTC):
  la debilidad descrita arriba, vista en vivo. Hoy el jitter, el RTT, la pérdida y las
  tasas de error alarman en ambas direcciones; las reglas de alerta de la Fase 4 no
  deberían notificar "por debajo de lo normal" en ellas.
* El máximo de 147 s es una caída inyectada de 12 segundos que en sí no se detectó. Una
  segunda caída en el mismo enlace dos minutos después se detectó dentro de su ventana de
  tolerancia, y la métrica acredita esa detección a las dos fallas.
* Una degradación lenta que empezó justo antes de la hora (magnitud 0.6, 109 minutos) no
  se marcó durante ella, en línea con los resultados fuera de línea para las
  degradaciones.
* Por sondeo, el detector en vivo tarda 7.6 ms en p50 y 9.9 ms en p95 en calcular las
  features y los puntajes. Las 12 anomalías que se abrieron en la hora se guardaron y se
  publicaron a lo mucho 50 ms después de que su muestra de apertura entró a Redis.
* Una hora es una muestra pequeña. Repite `make live-detection HOURS=24` en un stack que
  lleve un día corriendo.

## Inferencia en línea

El detector en línea (`netsight-detector`, ADR-0013) corre las mismas features, el mismo
modelo, la misma calibración y la misma histéresis un sondeo a la vez
(`netsight_ml.online`); las pruebas comprueban que abre anomalías exactamente en las
mismas muestras que la evaluación por lotes. La latencia del bloque de resultados son
las features más la puntuación de un sondeo de un dispositivo en un núcleo.

## Limitaciones

* Las fallas sintéticas, el simulador y los detectores vienen de los mismos autores. El
  split de prueba cambia todos los parámetros que puede, pero no el modelo de fallas en
  sí.
* Fuera de línea, el tráfico es la tasa del modelo en el instante del sondeo; en vivo,
  es el promedio sobre el intervalo de 15 segundos del contador, que es más suave. Las
  tasas de falsas alarmas en vivo se revisan aparte en la prueba de integración.
* La mayoría de las falsas alarmas del Isolation Forest en validación son ruido de hora
  pico de unas cuantas series (el RTT de un router a las 21:00 UTC, descartes que crecen
  con la utilización⁶), apenas por encima del umbral. Son errores reales del modelo y se
  cuentan como tales.
* Las features de ventana siguen siendo inusuales hasta 20 muestras después de que
  termina una anomalía. Fuera de línea, esas alarmas de seguimiento caen dentro de la
  tolerancia de 5 minutos; en línea pueden reabrir una anomalía corta, que la
  deduplicación de alertas (Fase 4) tiene que absorber.
