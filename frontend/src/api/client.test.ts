import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { API, server, token } from "../test/server";
import { ApiError, authFetch, describeError, unwrap } from "./client";
import { Session } from "./session";

const url = (path: string) => new URL(path, window.location.origin).toString();

describe("authFetch", () => {
  it("sends the access token", async () => {
    let seen: string | null = null;
    server.use(
      http.get(`${API}/devices`, ({ request }) => {
        seen = request.headers.get("Authorization");
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
    );
    const store = new Session();
    store.set("t1", 900);
    const response = await authFetch(store)(new Request(url("/api/v1/devices")));
    expect(response.status).toBe(200);
    expect(seen).toBe("Bearer t1");
  });

  it("refreshes once and retries after a 401", async () => {
    const seen: (string | null)[] = [];
    server.use(
      http.post(`${API}/auth/refresh`, () => token("t2")),
      http.get(`${API}/devices`, ({ request }) => {
        const auth = request.headers.get("Authorization");
        seen.push(auth);
        return auth === "Bearer t2"
          ? HttpResponse.json({ items: [], next_cursor: null })
          : new HttpResponse(null, { status: 401 });
      }),
    );
    const store = new Session();
    store.set("revoked", 900);
    const response = await authFetch(store)(new Request(url("/api/v1/devices")));
    expect(response.status).toBe(200);
    expect(seen).toEqual(["Bearer revoked", "Bearer t2"]);
  });

  it("logs out when the refresh fails too", async () => {
    server.use(
      http.post(`${API}/auth/refresh`, () => new HttpResponse(null, { status: 401 })),
      http.get(`${API}/devices`, () => new HttpResponse(null, { status: 401 })),
    );
    const store = new Session();
    store.set("revoked", 900);
    const response = await authFetch(store)(new Request(url("/api/v1/devices")));
    expect(response.status).toBe(401);
    expect(store.token).toBeNull();
  });

  it("leaves the auth endpoints alone", async () => {
    let seen: string | null = "unset";
    server.use(
      http.post(`${API}/auth/login`, ({ request }) => {
        seen = request.headers.get("Authorization");
        return new HttpResponse(null, { status: 401 });
      }),
    );
    const store = new Session();
    store.set("t1", 900);
    const response = await authFetch(store)(
      new Request(url("/api/v1/auth/login"), { method: "POST" }),
    );
    expect(response.status).toBe(401);
    expect(seen).toBeNull();
    expect(store.token).toBe("t1");
  });
});

describe("unwrap", () => {
  const response = (status: number, statusText = "") => new Response(null, { status, statusText });

  it("returns the data", () => {
    expect(unwrap({ data: { a: 1 }, response: response(200) })).toEqual({ a: 1 });
  });

  it("raises ApiError with the API's detail", () => {
    const call = () => unwrap({ error: { detail: "device not found" }, response: response(404) });
    expect(call).toThrow(ApiError);
    expect(call).toThrow("device not found");
    try {
      call();
    } catch (error) {
      expect(error).toMatchObject({ status: 404, name: "ApiError" });
    }
  });

  it("summarises validation errors and falls back to the status text", () => {
    expect(() => unwrap({ error: { detail: [{ msg: "bad" }] }, response: response(422) })).toThrow(
      "invalid request",
    );
    expect(() => unwrap({ error: "boom", response: response(500, "Server Error") })).toThrow(
      "Server Error",
    );
    expect(() => unwrap({ response: response(502) })).toThrow("request failed");
  });
});

describe("describeError", () => {
  it("explains each kind of failure in Spanish", () => {
    expect(describeError(new TypeError("Failed to fetch"))).toBe(
      "no se puede conectar con el servidor",
    );
    expect(describeError(new ApiError(401, "x"))).toBe("la sesión expiró, vuelve a iniciar sesión");
    expect(describeError(new ApiError(403, "x"))).toBe("no tienes permiso para ver esto");
    expect(describeError(new ApiError(404, "x"))).toBe("no se encontró");
    expect(describeError(new ApiError(429, "x"))).toBe("demasiadas solicitudes, espera un momento");
    expect(describeError(new ApiError(503, "x"))).toBe("el servidor no está disponible");
    expect(describeError(new ApiError(422, "x"))).toBe("la solicitud no es válida");
  });
});
