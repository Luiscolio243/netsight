import { http, HttpResponse, ws } from "msw";
import { setupServer } from "msw/node";
import { admin, alerts, anomaly, detail, devices, metrics, syslogEvents } from "./fixtures";

export const API = "*/api/v1";

export const liveLink = ws.link("ws://*/api/v1/ws/live");

const HOUR = 3_600_000;

export const token = (value = "access-token") =>
  HttpResponse.json({ access_token: value, token_type: "bearer", expires_in: 900 });

/** A signed-in browser: the refresh cookie is valid and every endpoint answers. */
export const handlers = [
  http.post(`${API}/auth/refresh`, () => token()),
  http.post(`${API}/auth/login`, () => token()),
  http.post(`${API}/auth/logout`, () => new HttpResponse(null, { status: 204 })),
  http.get(`${API}/auth/me`, () => HttpResponse.json(admin)),
  http.get(`${API}/devices`, ({ request }) => {
    const url = new URL(request.url);
    const status = url.searchParams.get("status");
    const q = url.searchParams.get("q");
    const items = devices.filter(
      (d) => (status === null || d.status === status) && (q === null || d.name.includes(q)),
    );
    return HttpResponse.json({ items, next_cursor: null });
  }),
  http.get(`${API}/devices/:name`, ({ params }) =>
    params.name === "core-rtr-01"
      ? HttpResponse.json(detail())
      : HttpResponse.json({ detail: "device not found" }, { status: 404 }),
  ),
  http.get(`${API}/devices/:name/metrics`, ({ request }) => {
    const query = new URL(request.url).searchParams;
    const span = Date.parse(query.get("end") ?? "") - Date.parse(query.get("start") ?? "");
    const resolution = span <= 24 * HOUR ? "raw" : span <= 31 * 24 * HOUR ? "5m" : "1h";
    return HttpResponse.json(metrics(resolution, query.get("interface") ?? "Te0/0/1"));
  }),
  http.get(`${API}/anomalies`, () => HttpResponse.json({ items: [anomaly()], next_cursor: null })),
  http.get(`${API}/syslog`, () => HttpResponse.json({ items: syslogEvents, next_cursor: null })),
  http.get(`${API}/alerts`, ({ request }) => {
    const query = new URL(request.url).searchParams;
    const status = query.get("status");
    const severity = query.getAll("severity");
    const device = query.get("device");
    const items = alerts.filter(
      (a) =>
        (status === null || a.status === status) &&
        (severity.length === 0 || severity.includes(a.severity)) &&
        (device === null || a.device === device),
    );
    return HttpResponse.json({ items, next_cursor: null });
  }),
  // The live endpoint accepts any token and subscription, and sends nothing on its own.
  liveLink.addEventListener("connection", ({ client }) => {
    client.addEventListener("message", (event) => {
      if (typeof event.data !== "string") return;
      const message = JSON.parse(event.data) as { type: string; devices?: unknown };
      if (message.type === "auth") {
        client.send(JSON.stringify({ type: "ready", expires_at: Date.now() / 1000 + 900 }));
      } else if (message.type === "subscribe") {
        client.send(JSON.stringify({ type: "subscribed", devices: message.devices }));
      }
    });
  }),
];

export const server = setupServer(...handlers);
