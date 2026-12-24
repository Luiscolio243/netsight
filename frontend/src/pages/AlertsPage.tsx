import { useState } from "react";
import { describeError } from "../api/client";
import { useAlerts } from "../api/queries";
import type { AlertStatus, Severity } from "../api/types";
import { AlertList } from "../components/AlertList";
import ui from "../components/ui.module.css";
import { ALERT_STATUS_LABEL, SEVERITY_LABEL } from "../lib/labels";
import { useNow } from "../lib/useLive";
import styles from "./AlertsPage.module.css";

const STATUS_FILTERS: { value: AlertStatus | null; label: string }[] = [
  { value: null, label: "Todas" },
  { value: "firing", label: "Activas" },
  { value: "resolved", label: "Resueltas" },
];

const SEVERITY_FILTERS: { value: Severity | null; label: string }[] = [
  { value: null, label: "Toda severidad" },
  { value: "critical", label: SEVERITY_LABEL.critical },
  { value: "warning", label: SEVERITY_LABEL.warning },
];

function Segmented<T>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { value: T; label: string }[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div className={ui.segmented} role="group" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.label}
          type="button"
          aria-pressed={value === o.value}
          onClick={() => {
            onChange(o.value);
          }}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function AlertsPage() {
  const [status, setStatus] = useState<AlertStatus | null>(null);
  const [severity, setSeverity] = useState<Severity | null>(null);
  const alerts = useAlerts({
    ...(status ? { status } : {}),
    ...(severity ? { severity } : {}),
  });
  const firing = useAlerts({ status: "firing", limit: 500 });
  const now = useNow(15_000);
  const active = firing.data?.items ?? [];

  return (
    <div className={styles.page}>
      <div className={styles.titleRow}>
        <h1>Alertas</h1>
        <span className="muted">Se actualiza cada 15 s</span>
      </div>
      <p className={styles.summary} role="status">
        {firing.data
          ? `${active.length} ${active.length === 1 ? "alerta activa" : "alertas activas"}` +
            `, ${active.filter((a) => a.severity === "critical").length} críticas`
          : "Cargando…"}
      </p>
      <section className={ui.card} aria-labelledby="alerts-heading">
        <div className={ui.cardHeader}>
          <h2 id="alerts-heading">
            {status === null ? "Historial" : `${ALERT_STATUS_LABEL[status]}s`}
          </h2>
        </div>
        <div className={ui.toolbar}>
          <Segmented
            label="Filtrar por estado"
            options={STATUS_FILTERS}
            value={status}
            onChange={setStatus}
          />
          <Segmented
            label="Filtrar por severidad"
            options={SEVERITY_FILTERS}
            value={severity}
            onChange={setSeverity}
          />
        </div>
        {alerts.isError ? (
          <p className={ui.error} role="alert">
            No se pudieron cargar las alertas: {describeError(alerts.error)}.
          </p>
        ) : (
          <div className={alerts.isPlaceholderData ? ui.stale : undefined}>
            <AlertList alerts={alerts.data?.items ?? []} showDevice now={now} />
          </div>
        )}
      </section>
    </div>
  );
}
