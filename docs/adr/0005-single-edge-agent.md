# ADR-0005: Un solo agente de borde con recolectores enchufables; tasas calculadas en el borde

- **Estado:** Aceptado; el ADR-0015 precisa con qué reloj se mide cada tasa
- **Fecha:** 2026-12-18

## Contexto

La recolección debe correr en Docker y en una Raspberry Pi (arm64) con poca memoria. Los
contadores SNMP de interfaz son acumulativos (Counter64) y hay que convertirlos en tasas,
contemplando el desbordamiento del contador y los reinicios del equipo.

## Decisión

- Un solo proceso asyncio, `netsight-agent`, corre los recolectores habilitados como
  tareas: el sondeo SNMP (pysnmp, v2c y v3), la sonda ICMP/TCP y el listener de syslog
  por UDP.
- La configuración es un archivo YAML validado con Pydantic (dispositivos, versión de
  SNMP y *referencias* a credenciales, intervalos). Los secretos vienen de variables de
  entorno, nunca del YAML.
- El agente guarda el contador anterior de cada interfaz y publica **tasas**; detecta los
  desbordamientos y reinicios con `sysUpTime` y descarta ese intervalo en vez de emitir
  un pico falso. El intervalo de cada tasa también sale de `sysUpTime` (ADR-0015).
- Un búfer en memoria acotado absorbe caídas cortas del bus; las muestras descartadas se
  cuentan y se exportan como métrica.
- El agente depende solo de `netsight_common` (sin FastAPI, SQLAlchemy ni librerías de
  ML).

## Consecuencias

- Una sola imagen pequeña que construir para amd64 y arm64, y un solo proceso que
  supervisar en la Pi.
- El backend no guarda estado de contadores.
- Si el agente se cae, se pierde el búfer en memoria; es aceptable para datos de
  monitoreo.
