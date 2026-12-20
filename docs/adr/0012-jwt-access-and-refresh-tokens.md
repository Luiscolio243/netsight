# ADR-0012: Short-lived JWT access tokens and an HttpOnly refresh cookie

- **Status:** Accepted
- **Date:** 2026-12-20

## Context

The dashboard and any script need authenticated access to the REST API and to the live
WebSocket. The stack prescribes JWT. Where a browser keeps a token decides what a
cross-site script (XSS) can steal and what cross-site requests (CSRF) can forge.
Sessions must also end when a user is deactivated or changes their password.

## Decision

- **Access token:** JWT (HS256), 15 minutes, audience `netsight-api`, claims `sub`
  (user id), `role`, `jti`. Sent as `Authorization: Bearer`. The dashboard keeps it **in
  memory only**, never in `localStorage`.
- **Refresh token:** JWT, 7 days, audience `netsight-refresh`, claim `ver` = the user's
  `token_version`. Sent only as an **HttpOnly, SameSite=Strict cookie scoped to
  `/api/v1/auth`** (`Secure` outside local HTTP development). `POST /auth/refresh` checks
  that the user is active and the version still matches, then issues a new access token
  and a new refresh cookie (sliding session).
- **Revocation:** deactivating a user or changing a password bumps `token_version`,
  which invalidates every refresh token of that user at once; access tokens are checked
  against the user row on each request, so deactivation is immediate there too.
- **WebSocket:** the browser cannot set headers on a WebSocket, and tokens in URLs end up
  in logs, so the client authenticates with its **first message** (`{"type": "auth"}`,
  within 5 s) and renews the token on the same socket before it expires; otherwise the
  server closes with code 4401.
- **Login throttling:** failed logins are limited per username and client IP (5 per
  5 minutes, `429` with `Retry-After`); unknown users take the same time to verify as
  known ones (a dummy argon2id hash), so the response time does not reveal accounts.
- The signing key comes from `NETSIGHT_JWT_SECRET` (≥ 32 characters; Secrets Manager in
  AWS). When it is unset, a random key is generated at start-up and a warning is logged.

## Consequences

- An XSS can use the API while the page is open but cannot read a credential that
  outlives the tab: the refresh token is not readable from JavaScript.
- CSRF cannot use the API: data endpoints need the bearer header, which a forged
  request cannot set; the cookie only reaches `/api/v1/auth`, with SameSite=Strict.
- One extra request per page load (refresh) and one every ~14 minutes.
- No server-side session store. The cost is that **logout only clears this browser's
  cookie**: a refresh token copied before logout stays valid until it expires or the
  password changes. A `jti` denylist would close that gap if it ever matters.
- Without `NETSIGHT_JWT_SECRET`, every API restart signs everyone out (fine locally;
  the deployment sets the secret). Several API replicas need the same secret.
