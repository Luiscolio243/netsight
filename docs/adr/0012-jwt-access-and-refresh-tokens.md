# ADR-0012: Tokens de acceso JWT de vida corta y una cookie de refresco HttpOnly

- **Estado:** Aceptado
- **Fecha:** 2026-12-20

## Contexto

El dashboard y cualquier script necesitan acceso autenticado a la API REST y al
WebSocket en vivo. El stack prescribe JWT. Dónde guarda el navegador un token decide qué
puede robar un script inyectado (XSS) y qué puede falsificar una petición desde otro
sitio (CSRF). Las sesiones también deben terminar cuando se desactiva a un usuario o
cambia su contraseña.

## Decisión

- **Token de acceso:** JWT (HS256), 15 minutos, audiencia `netsight-api`, claims `sub`
  (id del usuario), `role` y `jti`. Se envía como `Authorization: Bearer`. El dashboard
  lo guarda **solo en memoria**, nunca en `localStorage`.
- **Token de refresco:** JWT, 7 días, audiencia `netsight-refresh`, claim `ver` = el
  `token_version` del usuario. Se envía solo como una **cookie HttpOnly y
  SameSite=Strict limitada a `/api/v1/auth`** (`Secure` fuera del desarrollo local por
  HTTP). `POST /auth/refresh` comprueba que el usuario esté activo y que la versión siga
  coincidiendo, y emite un token de acceso nuevo y una cookie de refresco nueva (sesión
  deslizante).
- **Revocación:** desactivar a un usuario o cambiar una contraseña incrementa
  `token_version`, lo que invalida de golpe todos los tokens de refresco de ese usuario;
  los tokens de acceso se comprueban contra la fila del usuario en cada petición, así que
  ahí la desactivación también es inmediata.
- **WebSocket:** el navegador no puede poner encabezados en un WebSocket, y los tokens en
  URLs terminan en los logs, así que el cliente se autentica con su **primer mensaje**
  (`{"type": "auth"}`, dentro de 5 s) y renueva el token en el mismo socket antes de que
  expire; si no, el servidor cierra con el código 4401.
- **Límite de intentos de login:** los logins fallidos se limitan por usuario y por IP
  del cliente (5 cada 5 minutos, `429` con `Retry-After`); verificar un usuario que no
  existe tarda lo mismo que uno que sí (un hash argon2id de relleno), así que el tiempo
  de respuesta no revela qué cuentas existen.
- La llave de firma viene de `NETSIGHT_JWT_SECRET` (≥ 32 caracteres; Secrets Manager en
  AWS). Si no está definida, se genera una llave aleatoria al arrancar y se registra una
  advertencia.

## Consecuencias

- Un XSS puede usar la API mientras la página está abierta, pero no puede leer una
  credencial que sobreviva a la pestaña: el token de refresco no se puede leer desde
  JavaScript.
- Un CSRF no puede usar la API: los endpoints de datos necesitan el encabezado bearer,
  que una petición falsificada no puede poner; la cookie solo llega a `/api/v1/auth`, con
  SameSite=Strict.
- Una petición extra en cada carga de página (el refresco) y otra cada ~14 minutos.
- No hay almacén de sesiones en el servidor. El costo es que **cerrar sesión solo borra
  la cookie de este navegador**: un token de refresco copiado antes de cerrar sesión
  sigue siendo válido hasta que expira o cambia la contraseña. Una lista de `jti`
  revocados cerraría ese hueco si algún día importa.
- Sin `NETSIGHT_JWT_SECRET`, cada reinicio de la API cierra la sesión de todos (está bien
  en local; el despliegue define el secreto). Varias réplicas de la API necesitan el
  mismo secreto.
