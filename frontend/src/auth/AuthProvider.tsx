import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, ApiError, unwrap } from "../api/client";
import { session } from "../api/session";
import { AuthContext, type AuthContextValue, type AuthState } from "./context";

async function currentUser() {
  return unwrap(await api.GET("/api/v1/auth/me"));
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [state, setState] = useState<AuthState>({ status: "loading", user: null });

  // Restore the session from the refresh cookie on page load.
  useEffect(() => {
    const effect = { cancelled: false };
    void (async () => {
      const restored = (await session.refresh()) ? await currentUser().catch(() => null) : null;
      if (effect.cancelled) return;
      setState(
        restored
          ? { status: "authenticated", user: restored }
          : { status: "anonymous", user: null },
      );
    })();
    return () => {
      effect.cancelled = true;
    };
  }, []);

  // A failed refresh anywhere (expired or revoked session) logs the user out.
  useEffect(
    () =>
      session.subscribe(() => {
        if (session.token === null) {
          setState({ status: "anonymous", user: null });
          queryClient.clear();
        }
      }),
    [queryClient],
  );

  const login = useCallback(async (username: string, password: string) => {
    const result = await api.POST("/api/v1/auth/login", { body: { username, password } });
    if (result.response.status === 429) {
      throw new ApiError(429, "Too many failed attempts. Wait a few minutes and try again.");
    }
    if (result.response.status === 401) {
      throw new ApiError(401, "Wrong username or password.");
    }
    const token = unwrap(result);
    session.set(token.access_token, token.expires_in);
    setState({ status: "authenticated", user: await currentUser() });
  }, []);

  const logout = useCallback(async () => {
    await api.POST("/api/v1/auth/logout").catch(() => undefined);
    session.clear();
    setState({ status: "anonymous", user: null });
    queryClient.clear();
  }, [queryClient]);

  const value = useMemo<AuthContextValue>(() => ({ state, login, logout }), [state, login, logout]);
  return <AuthContext value={value}>{children}</AuthContext>;
}
