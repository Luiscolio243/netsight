import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LiveClient, liveUrl, type LiveBatch, type LiveStatus } from "./live";
import { RENEW_MARGIN_MS, Session } from "./session";

class FakeSocket {
  static readonly all: FakeSocket[] = [];
  readyState: number = WebSocket.CONNECTING;
  sent: unknown[] = [];
  closedWith: number | null = null;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;

  readonly url: string;

  constructor(url: string) {
    this.url = url;
    FakeSocket.all.push(this);
  }

  send(data: string) {
    this.sent.push(JSON.parse(data));
  }

  close(code = 1000) {
    this.closedWith = code;
    this.readyState = WebSocket.CLOSED;
    this.onclose?.({ code });
  }

  open() {
    this.readyState = WebSocket.OPEN;
    this.onopen?.();
  }

  receive(message: unknown) {
    this.onmessage?.({ data: typeof message === "string" ? message : JSON.stringify(message) });
  }

  drop(code = 1006) {
    this.readyState = WebSocket.CLOSED;
    this.onclose?.({ code });
  }
}

const flush = () => vi.advanceTimersByTimeAsync(0);

function setup(token: string | null = "t1") {
  const session = new Session();
  if (token !== null) session.set(token, 900);
  const batches: LiveBatch[] = [];
  const statuses: LiveStatus[] = [];
  const client = new LiveClient({
    url: "ws://test/api/v1/ws/live",
    session,
    onBatch: (b) => batches.push(b),
    onStatus: (s) => statuses.push(s),
    socketFactory: (url) => new FakeSocket(url) as unknown as WebSocket,
  });
  return { session, client, batches, statuses };
}

const last = () => {
  const socket = FakeSocket.all.at(-1);
  if (socket === undefined) throw new Error("no socket");
  return socket;
};

beforeEach(() => {
  vi.useFakeTimers();
  FakeSocket.all.length = 0;
});

afterEach(() => {
  vi.useRealTimers();
});

describe("LiveClient", () => {
  it("authenticates with the first message, then subscribes", async () => {
    const { client, statuses } = setup();
    client.subscribe(["r1"]);
    client.start();
    client.start(); // idempotent
    expect(FakeSocket.all).toHaveLength(1);
    last().open();
    await flush();
    expect(last().sent).toEqual([{ type: "auth", token: "t1" }]);
    last().receive({ type: "ready", expires_at: Date.now() / 1000 + 900 });
    expect(last().sent.at(-1)).toEqual({ type: "subscribe", devices: ["r1"] });
    expect(statuses).toEqual(["connecting", "live"]);

    client.subscribe("*");
    expect(last().sent.at(-1)).toEqual({ type: "subscribe", devices: "*" });
  });

  it("delivers metric batches and ignores anything else", async () => {
    const { client, batches } = setup();
    client.start();
    last().open();
    await flush();
    const batch = { type: "metrics", device: "r1", t: 1, ingested_at_ms: 2, samples: [] };
    last().receive(batch);
    last().receive("not json");
    last().receive({ type: "pong" });
    last().onmessage?.({ data: new ArrayBuffer(2) });
    expect(batches).toEqual([batch]);
  });

  it("reconnects with exponential backoff", async () => {
    const { client, statuses } = setup();
    client.start();
    last().drop();
    expect(statuses.at(-1)).toBe("offline");
    await vi.advanceTimersByTimeAsync(999);
    expect(FakeSocket.all).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(FakeSocket.all).toHaveLength(2);
    last().drop();
    await vi.advanceTimersByTimeAsync(1_999);
    expect(FakeSocket.all).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(FakeSocket.all).toHaveLength(3);
  });

  it("reconnects at once with a fresh token after 4401", async () => {
    const { client } = setup();
    client.start();
    last().drop(4401);
    await flush();
    expect(FakeSocket.all).toHaveLength(2);
  });

  it("renews the token before it expires", async () => {
    const { client } = setup();
    client.start();
    last().open();
    await flush();
    last().receive({ type: "ready", expires_at: (Date.now() + 2 * RENEW_MARGIN_MS) / 1000 });
    const sentBefore = last().sent.length;
    await vi.advanceTimersByTimeAsync(RENEW_MARGIN_MS + 10);
    expect(last().sent.length).toBe(sentBefore + 1);
    expect(last().sent.at(-1)).toMatchObject({ type: "auth" });
  });

  it("gives up when logged out", async () => {
    const { client } = setup(null);
    client.start();
    last().open();
    await flush();
    expect(last().closedWith).toBe(1000);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(FakeSocket.all).toHaveLength(1);
  });

  it("stops without reconnecting", async () => {
    const { client } = setup();
    client.start();
    const socket = last();
    client.stop();
    expect(socket.closedWith).toBe(1000);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(FakeSocket.all).toHaveLength(1);
  });
});

describe("liveUrl", () => {
  it("follows the page scheme", () => {
    expect(liveUrl({ protocol: "https:", host: "nms.example" } as Location)).toBe(
      "wss://nms.example/api/v1/ws/live",
    );
    expect(liveUrl({ protocol: "http:", host: "localhost:8081" } as Location)).toBe(
      "ws://localhost:8081/api/v1/ws/live",
    );
  });
});
