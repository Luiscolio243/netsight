# ADR-0003: Precision, recall y F1 por evento con una ventana de tolerancia explícita

- **Estado:** Aceptado; parámetros fijados en la Fase 3 (ver *Parámetros* abajo y
  `docs/evaluation.md`)
- **Fecha:** 2026-12-18

## Contexto

Las fallas de red son intervalos (un enlace pasa 4 minutos caído), mientras que los
detectores emiten alarmas sobre muestras individuales. Las métricas punto por punto
premian las fallas largas, castigan a un detector que dispara una sola vez en el momento
correcto y se pueden inflar con trucos de "ajuste por punto". A un operador le importan
dos cosas: si se detectó el incidente y cuántos incidentes falsos se levantaron.

## Decisión

- Una falla etiquetada es un intervalo `[inicio, fin]`.
- Una falla se considera **detectada** si al menos una alarma cae dentro de
  `[inicio, fin + tolerancia]`. La tolerancia es un parámetro explícito y documentado.
- Las alarmas que quedan fuera de todas las ventanas de tolerancia se agrupan en
  **eventos de falso positivo** (las alarmas consecutivas más cercanas que un umbral de
  separación cuentan como un solo evento).
- Precision = eventos de alarma que detectan una falla / todos los eventos de alarma;
  recall = fallas detectadas / todas las fallas; F1 es su media armónica.
- **Retraso de detección** = primera alarma dentro de la ventana − inicio de la falla;
  se reporta la mediana y el p95, aparte del F1.
- La misma definición se aplica al set sintético de prueba y a NAB (con las ventanas de
  anomalía etiquetadas de NAB); el puntaje propio de NAB se puede reportar además.

## Parámetros (Fase 3)

- Tolerancia: **300 s** después de que termina la falla. Una detección cuenta para una
  falla solo si está en una serie que la falla afecta (mismo dispositivo, misma
  interfaz en las fallas de interfaz, una métrica que la falla altera); en cualquier
  otra serie es una falsa alarma.
- Eventos de falso positivo: por dispositivo, un grupo empieza en una falsa alarma y
  absorbe las falsas alarmas que se abren menos de **300 s** después de ella. Los grupos
  no se encadenan, así que un detector que alarma todo el día no puede quedar reducido a
  un solo evento.
- Una alarma es la *apertura de una anomalía* (dos de las últimas tres muestras
  marcadas), no una sola muestra marcada; ver `docs/evaluation.md`.
- NAB: la propia ventana es la tolerancia (sin holgura extra); las falsas alarmas se
  agrupan por serie, separadas 20 intervalos de muestreo. El puntaje propio de NAB no se
  reporta.

## Consecuencias

- Los resultados son comparables entre modelos y honestos con las falsas alarmas.
- El valor de la tolerancia cambia los números, así que siempre se imprime junto a
  ellos.
- El código de evaluación tiene pruebas unitarias sobre casos hechos a mano (bordes
  exactos, fallas que se traslapan, ráfagas de alarmas).
