import { Link, NavLink, Outlet } from "react-router";
import { useAuth } from "../auth/context";
import { ROLE_LABEL } from "../lib/labels";
import styles from "./Layout.module.css";

export function Layout() {
  const { state, logout } = useAuth();
  return (
    <div className={styles.shell}>
      <header className={styles.header}>
        <Link to="/" className={styles.brand}>
          <img src="/favicon.svg" alt="" width={22} height={22} />
          NetSight
        </Link>
        <nav className={styles.nav} aria-label="Secciones">
          <NavLink to="/" end className={({ isActive }) => (isActive ? styles.active : undefined)}>
            Dispositivos
          </NavLink>
          <NavLink
            to="/alerts"
            className={({ isActive }) => (isActive ? styles.active : undefined)}
          >
            Alertas
          </NavLink>
        </nav>
        {state.user && (
          <div className={styles.user}>
            <span>
              {state.user.username} <span className="muted">({ROLE_LABEL[state.user.role]})</span>
            </span>
            <button
              type="button"
              className={styles.logout}
              onClick={() => {
                void logout();
              }}
            >
              Cerrar sesión
            </button>
          </div>
        )}
      </header>
      <main className={styles.main}>
        <Outlet />
      </main>
    </div>
  );
}
