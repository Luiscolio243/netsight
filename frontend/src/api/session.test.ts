import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { API, server, token } from "../test/server";
import { RENEW_MARGIN_MS, Session } from "./session";

describe("Session", () => {
  it("keeps the token in memory and notifies listeners", () => {
    const store = new Session(() => 1_000);
    const listener = vi.fn();
    const unsubscribe = store.subscribe(listener);
    store.set("abc", 900);
    expect(store.token).toBe("abc");
    expect(store.expiresAt).toBe(901_000);
    store.clear();
    store.clear(); // already clear: no second notification
    expect(store.token).toBeNull();
    expect(listener).toHaveBeenCalledTimes(2);
    unsubscribe();
    store.set("x", 1);
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("returns the current token while it is fresh", async () => {
    const store = new Session(() => 0);
    expect(await store.freshToken()).toBeNull();
    store.set("current", 900);
    expect(await store.freshToken()).toBe("current");
  });

  it("refreshes a token that is about to expire", async () => {
    let now = 0;
    const store = new Session(() => now);
    store.set("old", 900);
    now = 900_000 - RENEW_MARGIN_MS + 1;
    server.use(http.post(`${API}/auth/refresh`, () => token("new")));
    expect(await store.freshToken()).toBe("new");
  });

  it("shares one refresh call between concurrent callers", async () => {
    let calls = 0;
    server.use(
      http.post(`${API}/auth/refresh`, () => {
        calls += 1;
        return token("shared");
      }),
    );
    const store = new Session();
    const results = await Promise.all([store.refresh(), store.refresh(), store.refresh()]);
    expect(results).toEqual([true, true, true]);
    expect(calls).toBe(1);
    expect(store.token).toBe("shared");
  });

  it("clears the session when the refresh cookie is rejected", async () => {
    server.use(http.post(`${API}/auth/refresh`, () => new HttpResponse(null, { status: 401 })));
    const store = new Session();
    store.set("old", 900);
    expect(await store.refresh()).toBe(false);
    expect(store.token).toBeNull();
  });

  it("keeps the session when the network is down", async () => {
    server.use(http.post(`${API}/auth/refresh`, () => HttpResponse.error()));
    const store = new Session();
    store.set("old", 900);
    expect(await store.refresh()).toBe(false);
    expect(store.token).toBe("old");
  });
});
