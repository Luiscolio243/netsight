import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, ApiError, describeError, unwrap } from "../api/client";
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
    const status = result.response.status;
    if (status === 429) {
      throw new ApiError(
        429,
        "Demasiados intentos fallidos. Espera unos minutos e inténtalo de nuevo.",
      );
    }
    if (status === 401) throw new ApiError(401, "Usuario o contraseña incorrectos.");
    if (!result.response.ok) {
      throw new ApiError(
        status,
        `No se pudo iniciar sesión: ${describeError(new ApiError(status, ""))}.`,
      );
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
