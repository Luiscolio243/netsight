# ADR-0015: Tasas con el reloj del equipo y línea base con media recortada

- **Estado:** Aceptado; precisa el ADR-0005 (cómo se calcula una tasa) y el ADR-0013
  (cómo se ajusta la línea base)
- **Fecha:** 2026-12-24

## Contexto

El agente dividía el aumento de cada contador entre el tiempo de su reloj monotónico. Ese
reloj se detiene mientras la máquina está suspendida; los contadores y el `sysUpTime` de
los equipos, no. El 2026-12-24 a las 02:22 UTC, tras 3.7 días suspendida, el aumento de
esos días se repartió entre unos 14 s: tasas de hasta 201,465 errores/s y 46.5 Tbps en
interfaces de 10 Gb/s.

Esos datos pasaron a la línea base. Cada intervalo de 15 minutos era el promedio de sus
muestras, y el STL robusto no absorbe un intervalo miles de veces fuera de lugar. Con la
historia guardada de `edge-rtr-06`, los errores "esperados" llegaban a 4,680 por segundo.
Un pico real de 3/s quedaba como `below_normal` y la regla `sin-avisos-por-mejoras` lo
callaba: **un dato falso ocultaba fallas reales**.

Son dos fallas distintas. Corregir el agente quita esta causa, pero la línea base tiene
que resistir cualquier otro dato absurdo (un equipo con un contador defectuoso, por
ejemplo).

## Decisión

**Tasas (agente)**

- El intervalo de una tasa es la diferencia de `sysUpTime` entre dos lecturas. Es el reloj
  que avanza junto con los contadores.
- `sysUpTime` se lee **justo después** de los contadores de interfaz. Así, una suspensión a
  mitad de un sondeo se nota en ese mismo sondeo.
- Si el tiempo del equipo y el del agente difieren **más de 5 s** entre dos sondeos, los
  contadores de ese sondeo no se usan ni se guardan: el siguiente empieza de cero. Se
  pierden dos sondeos de tasas (30 s con sondeos cada 15 s); el estado del enlace, CPU,
  memoria y uptime se siguen reportando.
- Los reinicios (`sysUpTime` retrocede) y la vuelta de los contadores de 32 bits se tratan
  igual que antes.
- Un equipo que no reporta `sysUpTime` usa el reloj del agente. Dos lecturas con relojes
  distintos no dan una tasa.
- `netsight_agent_snmp_rate_resets_total{reason}` cuenta cada descarte (`reboot`,
  `clock_mismatch`, `clock_changed`).

**Línea base (detector)**

- Cada intervalo de 15 minutos es una **media recortada**: sin el 10 % más alto ni el 10 %
  más bajo de sus muestras, y al menos una por lado si hay tres o más. Con uno o dos datos
  se promedia todo, porque no hay forma de saber cuál está mal.

## Alternativas

- **Conservar el promedio de toda la suspensión** (dividir entre los 3.7 días). No es una
  tasa inflada, pero se guardaría como el valor de *ahora* algo que el agente no observó.
- **Solo comparar los relojes y seguir dividiendo entre el del agente.** Deja pasar las
  suspensiones más cortas que la tolerancia, con tasas algo infladas. Con `sysUpTime` como
  intervalo, la tolerancia solo decide qué se descarta.
- **Comparar contra el reloj de pared del agente.** Tras una suspensión puede tardar en
  corregirse dentro de la máquina virtual de Docker, y salta con los ajustes de NTP.
- **Quitar solo el valor más alto y el más bajo.** Falla con dos datos absurdos en el mismo
  intervalo.
- **Mediana.** Resiste igual, pero se aleja más del promedio en métricas asimétricas.
  Peor desplazamiento de lo esperado en 6 equipos del set de validación, en múltiplos del
  ruido de cada serie:

  | Caso | Media | Quitar 1 por lado | **Recorte 10 %** | Mediana |
  |---|---:|---:|---:|---:|
  | Errores, 1 dato absurdo | 28,080 | 4.3 | **1.6** | 4.2 |
  | Errores, 2 datos absurdos | 56,170 | 29,060 | **1.6** | 4.2 |
  | Descartes sin datos absurdos, distancia a la media | 0 | 2.0 | **14.7** | 294 |

- **Borrar los datos falsos ya guardados.** No hace falta para recuperar la línea base (ver
  abajo).

## Consecuencias

- Con la misma historia guardada, sin borrar nada, lo esperado en `edge-rtr-06` baja de
  4,680 a 10.9 errores/s. Lo que queda viene de fallas reales del día anterior, que la
  línea base todavía aprende (`docs/evaluation.md`).
- El z-score móvil, el modelo por defecto, no cambia (F1 0.955 en el set de prueba, 0.333 en
  NAB): no usa la línea base para puntuar.
- Los otros dos modelos sí cambian, no siempre para bien: STL baja de 0.833 a 0.813 en el
  set de prueba y sube de 0.038 a 0.171 en NAB; el Isolation Forest no muestra un cambio
  claro en el set de prueba (0.870 → 0.888 en Windows, 0.898 → 0.876 en Linux) y baja en NAB
  (0.232 → 0.189 y 0.255 → 0.172). El dueño decidió conservar el recorte (2026-12-30): el
  costo recae en modelos que no están activos. Detalle en `docs/evaluation.md`.
- La historia de más de un día se lee como promedios de 5 minutos, tres por intervalo. Ahí
  el recorte aguanta un promedio contaminado, no dos. Tampoco protege un intervalo que solo
  tiene una o dos muestras, como el que está en curso cuando el detector arranca.
- **Fuera de esta decisión:** el z-score móvil compara contra la media y la desviación de
  las 240 muestras anteriores, sin recorte. Un dato absurdo las infla y deja esa serie casi
  sin detección hasta que sale de la ventana (una hora). Corregirlo cambia el modelo por
  defecto y obliga a recalibrarlo.
- Un equipo cuyo `sysUpTime` avanza a saltos de más de 5 s perderá tasas de vez en cuando;
  el contador de descartes lo muestra.
