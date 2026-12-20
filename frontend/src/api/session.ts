import type { TokenResponse } from "./types";

/** Refresh this long before the access token expires. */
export const RENEW_MARGIN_MS = 60_000;
export const REFRESH_PATH = "/api/v1/auth/refresh";

type Listener = () => void;

interface TokenState {
  token: string;
  expiresAt: number;
}

/**
 * The access token lives only in memory (never in localStorage), so a script injected
 * into the page cannot read a long-lived credential. The refresh token is an HttpOnly
 * cookie the browser sends to the auth endpoints only (ADR-0012).
 */
export class Session {
  private state: TokenState | null = null;
  private readonly listeners = new Set<Listener>();
  private refreshing: Promise<boolean> | null = null;
  private readonly clock: () => number;

  constructor(clock: () => number = Date.now) {
    this.clock = clock;
  }

  get token(): string | null {
    return this.state?.token ?? null;
  }

  get expiresAt(): number | null {
    return this.state?.expiresAt ?? null;
  }

  set(token: string, expiresInS: number): void {
    this.state = { token, expiresAt: this.clock() + expiresInS * 1000 };
    this.emit();
  }

  clear(): void {
    if (this.state === null) return;
    this.state = null;
    this.emit();
  }

  subscribe(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** The current token, refreshed first when it is about to expire; null when logged out. */
  async freshToken(): Promise<string | null> {
    if (this.state === null) return null;
    if (this.state.expiresAt - this.clock() > RENEW_MARGIN_MS) return this.state.token;
    return (await this.refresh()) ? this.token : null;
  }

  /** Exchange the refresh cookie for a new access token. Concurrent callers share one call. */
  refresh(): Promise<boolean> {
    this.refreshing ??= this.doRefresh().finally(() => {
      this.refreshing = null;
    });
    return this.refreshing;
  }

  private async doRefresh(): Promise<boolean> {
    let response: Response;
    try {
      response = await fetch(new URL(REFRESH_PATH, window.location.origin), {
        method: "POST",
        credentials: "same-origin",
      });
    } catch {
      return false; // offline: keep the current state, the next call retries
    }
    if (!response.ok) {
      this.clear();
      return false;
    }
    const body = (await response.json()) as TokenResponse;
    this.set(body.access_token, body.expires_in);
    return true;
  }

  private emit(): void {
    for (const listener of this.listeners) listener();
  }
}

export const session = new Session();
