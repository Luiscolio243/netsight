# ADR-0007: Monorepo con workspace de uv y un paquete compartido `libs/common`

- **Estado:** Aceptado
- **Fecha:** 2026-12-18

## Contexto

Cuatro componentes de Python (agente/simulador, backend, ml y código compartido) viven
en un mismo repositorio. Deben compartir los esquemas de mensajes, el `MessageBus` y los
modelos de datos sintéticos, y el agente de borde debe seguir siendo pequeño. El
proyecto apunta a Python 3.12, que no estaba instalado en la máquina de desarrollo.

## Decisión

- **uv** maneja las dependencias y la instalación de Python (instala 3.12 sin tocar
  otros Python del sistema).
- Un solo **workspace de uv** en la raíz del repositorio, con los miembros
  `libs/common`, `collectors`, `backend` y `ml`, un solo lockfile (`uv.lock`), estructura
  `src/` y `tests/` por miembro.
- `libs/common` (`netsight_common`) contiene los esquemas, el `MessageBus` y sus
  implementaciones, utilidades de logs y métricas, y los modelos sintéticos de tráfico y
  fallas (numpy como extra opcional, para que el agente no lo arrastre).
- La configuración de herramientas se comparte en la raíz: ruff (lint y formato), mypy
  `--strict`, pytest, coverage (≥ 70 % en `backend/` y `ml/`) y pre-commit.
- Cada Dockerfile instala solo el miembro que necesita a partir del lockfile compartido.

## Consecuencias

- Instalaciones reproducibles en todos lados (local, CI, imágenes) a partir de un solo
  lockfile.
- Agrega `libs/` a la estructura descrita en `CLAUDE.md`.
- Quien contribuya necesita uv; el `Makefile` envuelve los comandos comunes.
