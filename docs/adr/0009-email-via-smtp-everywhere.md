# ADR-0009: Correo por SMTP en todos los entornos

- **Estado:** Aceptado
- **Fecha:** 2026-12-18

## Contexto

Las alertas se envían por correo a través de un servidor SMTP local durante el
desarrollo y a través de Amazon SES en AWS. Dos caminos de código (SMTP en local, la API
de SES en la nube) harían que el camino de la nube solo se ejercitara en la nube.

## Decisión

- El alerter tiene un solo notificador SMTP (asíncrono).
- En local apunta a **Mailpit**, cuya interfaz web muestra los correos recibidos durante
  el demo.
- En AWS apunta a la **interfaz SMTP de SES**, con credenciales SMTP guardadas en
  Secrets Manager.

## Consecuencias

- El mismo código se prueba en local y corre en la nube; solo cambia la configuración.
- Las restricciones del sandbox de SES (destinatarios verificados) aplican en AWS y
  quedan documentadas.
