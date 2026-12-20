import { useState, type SubmitEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";
import { ApiError } from "../api/client";
import { useAuth } from "../auth/context";
import ui from "../components/ui.module.css";
import styles from "./LoginPage.module.css";

function redirectTarget(state: unknown): string {
  if (typeof state === "object" && state !== null && "from" in state) {
    const from = state.from;
    if (typeof from === "string" && from.startsWith("/") && !from.startsWith("//")) return from;
  }
  return "/";
}

export function LoginPage() {
  const { state, login } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const target = redirectTarget(location.state);

  if (state.status === "authenticated") return <Navigate to={target} replace />;

  async function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password);
      await navigate(target, { replace: true });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "No se puede conectar con el servidor.");
      setBusy(false);
    }
  }

  return (
    <div className={styles.page}>
      <form
        className={`${ui.card ?? ""} ${styles.form}`}
        onSubmit={(e) => {
          void submit(e);
        }}
      >
        <div className={styles.brand}>
          <img src="/favicon.svg" alt="" width={28} height={28} />
          <h1>NetSight</h1>
        </div>
        <p className="muted">Inicia sesión en el panel de monitoreo de red.</p>
        <label className={styles.field}>
          Usuario
          <input
            className={ui.input}
            name="username"
            autoComplete="username"
            required
            value={username}
            onChange={(e) => {
              setUsername(e.target.value);
            }}
          />
        </label>
        <label className={styles.field}>
          Contraseña
          <input
            className={ui.input}
            name="password"
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
            }}
          />
        </label>
        {error && (
          <p role="alert" className={ui.error}>
            {error}
          </p>
        )}
        <button
          type="submit"
          className={`${ui.button ?? ""} ${ui.primary ?? ""}`}
          disabled={busy || state.status === "loading"}
        >
          {busy ? "Iniciando sesión…" : "Iniciar sesión"}
        </button>
      </form>
    </div>
  );
}
