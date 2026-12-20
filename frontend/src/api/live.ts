import { session as defaultSession, RENEW_MARGIN_MS, type Session } from "./session";

export interface LiveSample {
  metric: string;
  interface: string | null;
  value: number;
}

export interface LiveBatch {
  device: string;
  t: number;
  ingested_at_ms: number;
  samples: LiveSample[];
}

export type LiveStatus = "connecting" | "live" | "offline";

export interface LiveOptions {
  url?: string;
  session?: Session;
  onBatch: (batch: LiveBatch) => void;
  onStatus?: (status: LiveStatus) => void;
  socketFactory?: (url: string) => WebSocket;
}

const CLOSE_UNAUTHORIZED = 4401;
const MAX_BACKOFF_MS = 30_000;

export function liveUrl(location: Location = window.location): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/api/v1/ws/live`;
}

/**
 * Live metric batches over the API's WebSocket. Authenticates with the first message
 * (the token never goes in the URL), renews the token before it expires, and
 * reconnects with exponential backoff.
 */
export class LiveClient {
  private socket: WebSocket | null = null;
  private devices: string[] | "*" = [];
  private stopped = true;
  private backoffMs = 1000;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private renewTimer: ReturnType<typeof setTimeout> | null = null;
  private readonly session: Session;
  private readonly url: string;
  private readonly options: LiveOptions;

  constructor(options: LiveOptions) {
    this.options = options;
    this.session = options.session ?? defaultSession;
    this.url = options.url ?? liveUrl();
  }

  start(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.connect();
  }

  stop(): void {
    this.stopped = true;
    this.clearTimers();
    const socket = this.socket;
    this.socket = null;
    socket?.close(1000, "bye");
  }

  subscribe(devices: string[] | "*"): void {
    this.devices = devices;
    this.send({ type: "subscribe", devices });
  }

  private connect(): void {
    if (this.stopped) return;
    this.options.onStatus?.("connecting");
    const socket = (this.options.socketFactory ?? ((u: string) => new WebSocket(u)))(this.url);
    this.socket = socket;
    socket.onopen = () => {
      void this.authenticate(socket);
    };
    socket.onmessage = (event: MessageEvent) => {
      this.onMessage(socket, event.data);
    };
    socket.onclose = (event: CloseEvent) => {
      if (this.socket !== socket) return;
      this.socket = null;
      this.clearTimers();
      this.options.onStatus?.("offline");
      if (this.stopped) return;
      const delay = event.code === CLOSE_UNAUTHORIZED ? 0 : this.backoffMs;
      this.backoffMs = Math.min(this.backoffMs * 2, MAX_BACKOFF_MS);
      this.reconnectTimer = setTimeout(() => {
        this.connect();
      }, delay);
    };
  }

  private async authenticate(socket: WebSocket): Promise<void> {
    const token = await this.session.freshToken();
    if (token === null) {
      socket.close(1000, "logged out");
      this.stopped = true;
      return;
    }
    if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "auth", token }));
  }

  private onMessage(socket: WebSocket, data: unknown): void {
    if (typeof data !== "string") return;
    let message: { type?: string; expires_at?: number } & Partial<LiveBatch>;
    try {
      message = JSON.parse(data) as typeof message;
    } catch {
      return;
    }
    switch (message.type) {
      case "ready":
        this.backoffMs = 1000;
        this.options.onStatus?.("live");
        this.scheduleRenewal(socket, message.expires_at ?? 0);
        this.send({ type: "subscribe", devices: this.devices });
        break;
      case "metrics":
        this.options.onBatch(message as LiveBatch);
        break;
      default:
        break;
    }
  }

  private scheduleRenewal(socket: WebSocket, expiresAtS: number): void {
    if (this.renewTimer !== null) clearTimeout(this.renewTimer);
    const delay = Math.max(0, expiresAtS * 1000 - Date.now() - RENEW_MARGIN_MS);
    this.renewTimer = setTimeout(() => {
      void this.authenticate(socket);
    }, delay);
  }

  private send(message: object): void {
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(message));
  }

  private clearTimers(): void {
    if (this.reconnectTimer !== null) clearTimeout(this.reconnectTimer);
    if (this.renewTimer !== null) clearTimeout(this.renewTimer);
    this.reconnectTimer = null;
    this.renewTimer = null;
  }
}
