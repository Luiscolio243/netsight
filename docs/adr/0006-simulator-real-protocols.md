# ADR-0006: El simulador de dispositivos habla protocolos reales, más un modo directo

- **Estado:** Aceptado
- **Fecha:** 2026-12-18

## Contexto

El proyecto debe correr de punta a punta sin hardware, y la calidad de la detección se
debe medir contra fallas conocidas. Un simulador que escribe directo al bus es sencillo,
pero deja el código de SNMP, syslog y sondeo sin probar fuera de las pruebas unitarias.

## Decisión

- `netsight-simulator` sirve N dispositivos virtuales con **protocolos reales**:
  - un agente SNMP (v2c y v3) con valores de IF-MIB, HOST-RESOURCES-MIB y SNMPv2-MIB,
    donde los contadores son la integral de la tasa simulada;
  - mensajes de syslog por UDP (por ejemplo, enlace arriba/abajo durante el flapping);
  - un endpoint de eco UDP por dispositivo (RFC 862, como `udp-echo` de Cisco IP SLA) que
    responde después del RTT simulado y descarta paquetes según la pérdida simulada.
- Fallas: caída de enlace, saturación, pérdida de paquetes, flapping y degradación
  gradual. Se programan a partir de una semilla y también se pueden disparar con una
  pequeña API HTTP de control.
- Cada falla se escribe en un **registro de verdad de campo** (ground truth) que se usa
  para medir el retraso de detección.
- Un **modo directo** publica directo al bus para las pruebas de carga (capacidad del
  pipeline).
- Un comando de backfill genera historia pasada para que el dashboard y el detector
  tengan contexto justo después de `docker compose up`.
- Los modelos de tráfico y de fallas viven en `netsight_common.synth` y se comparten con
  el generador del dataset etiquetado fuera de línea en `ml/`.

## Consecuencias

- El código real del agente corre en cada sesión local y en la prueba de integración.
- ICMP no se puede simular sin `tc netem`; ICMP sigue soportado para equipos reales y el
  simulador ejercita en su lugar la sonda de eco UDP.
- Eco UDP en vez de eco TCP: el kernel responde el handshake de una conexión TCP, así que
  un simulador en espacio de usuario no podría inyectarle retraso ni pérdida por
  paquete. *(Enmienda del 2026-12-19, durante la Fase 1.)*
- Un responder SNMP en Python no llega a los volúmenes de la prueba de carga; para eso
  está el modo directo.
