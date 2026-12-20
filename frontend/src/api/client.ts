import createClient from "openapi-fetch";
import type { paths } from "./schema";
import { session, type Session } from "./session";

const AUTH_PATHS = new Set(["/api/v1/auth/login", "/api/v1/auth/refresh", "/api/v1/auth/logout"]);

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function withToken(request: Request, token: string | null): Request {
  if (token === null) return request;
  const headers = new Headers(request.headers);
  headers.set("Authorization", `Bearer ${token}`);
  return new Request(request, { headers });
}

/**
 * fetch for API calls: adds the access token, and on a 401 refreshes it once and
 * retries. If the refresh fails too, the session is cleared (the app shows the login).
 */
export function authFetch(store: Session = session) {
  return async (request: Request): Promise<Response> => {
    if (AUTH_PATHS.has(new URL(request.url).pathname)) return fetch(request);
    const retry = request.clone();
    const first = await fetch(withToken(request, await store.freshToken()));
    if (first.status !== 401) return first;
    if (!(await store.refresh())) {
      store.clear();
      return first;
    }
    return fetch(withToken(retry, store.token));
  };
}

export const api = createClient<paths>({
  baseUrl: window.location.origin,
  fetch: authFetch(),
});

function detail(error: unknown): string | null {
  if (typeof error === "object" && error !== null && "detail" in error) {
    const value = error.detail;
    if (typeof value === "string") return value;
    if (Array.isArray(value)) return "invalid request";
  }
  return null;
}

/** The data of an openapi-fetch result, or an ApiError carrying the status and detail. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || result.data === undefined) {
    throw new ApiError(
      result.response.status,
      detail(result.error) ?? (result.response.statusText || "request failed"),
    );
  }
  return result.data;
}
