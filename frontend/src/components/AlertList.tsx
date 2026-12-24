import { Link } from "react-router";
import type { AlertOut, DeliveryOut } from "../api/types";
import { latestByChannel } from "../lib/alerts";
import { formatDateTime, formatDuration, formatLatency } from "../lib/format";
import {
  ALERT_STATUS_LABEL,
  CHANNEL_LABEL,
  DELIVERY_STATUS_LABEL,
  NOTICE_KIND_LABEL,
  metricLabel,
} from "../lib/labels";
import { SeverityBadge } from "./StatusBadge";
import ui from "./ui.module.css";
import styles from "./AlertList.module.css";

interface Props {
  alerts: readonly AlertOut[];
  showDevice?: boolean;
  /** Epoch ms used as the end of alerts still firing. */
  now: number;
}

const DELIVERY_ICON: Record<DeliveryOut["status"], string> = {
  sent: "✓",
  failed: "✕",
  pending: "…",
  cancelled: "–",
};

function deliveryText(d: DeliveryOut): string {
  const label = `${CHANNEL_LABEL[d.channel]}: ${DELIVERY_STATUS_LABEL[d.status].toLowerCase()}`;
  if (d.status === "sent" && d.kind !== "resolved" && d.latency_s !== null) {
    return `${label} en ${formatLatency(d.latency_s)}`;
  }
  if (d.status === "pending" && d.attempts > 0) return `${label} (intento ${d.attempts})`;
  return label;
}

function Delivery({ delivery }: { delivery: DeliveryOut }) {
  return (
    <span
      className={`${styles.delivery} ${styles[delivery.status] ?? ""}`}
      title={delivery.error ?? undefined}
    >
      <span aria-hidden="true" className={styles.deliveryIcon}>
        {DELIVERY_ICON[delivery.status]}
      </span>
      {deliveryText(delivery)}
    </span>
  );
}

function History({ deliveries }: { deliveries: readonly DeliveryOut[] }) {
  return (
    <details className={styles.history}>
      <summary>Historial de avisos ({deliveries.length})</summary>
      <div className={ui.tableWrap}>
        <table className={ui.table}>
          <thead>
            <tr>
              <th>Aviso</th>
              <th>Canal</th>
              <th>Estado</th>
              <th className="num">Intentos</th>
              <th>Enviado</th>
              <th className="num">Latencia</th>
              <th>Error</th>
            </tr>
          </thead>
          <tbody>
            {deliveries.map((d) => (
              <tr key={d.id}>
                <td>{NOTICE_KIND_LABEL[d.kind]}</td>
                <td>{CHANNEL_LABEL[d.channel]}</td>
                <td>{DELIVERY_STATUS_LABEL[d.status]}</td>
                <td className="num">{d.attempts}</td>
                <td>{d.notified_at === null ? "–" : formatDateTime(d.notified_at)}</td>
                <td className="num">{d.kind === "resolved" ? "–" : formatLatency(d.latency_s)}</td>
                <td className={styles.error}>{d.error ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

function where(a: AlertOut): string {
  return [a.interface, a.metric === null ? null : metricLabel(a.metric)]
    .filter(Boolean)
    .join(" · ");
}

/** Alerts newest first, with what was sent where. */
export function AlertList({ alerts, showDevice = false, now }: Props) {
  if (alerts.length === 0) {
    return <p className={styles.empty}>Sin alertas.</p>;
  }
  return (
    <ul className={styles.list}>
      {alerts.map((a) => {
        const end = a.resolved_at === null ? now : Date.parse(a.resolved_at);
        const latest = latestByChannel(a.deliveries);
        return (
          <li key={a.id} className={`${styles.item} ${styles[a.severity] ?? ""}`}>
            <div className={styles.head}>
              <SeverityBadge severity={a.severity} />
              {showDevice && a.device !== null && (
                <Link to={`/devices/${encodeURIComponent(a.device)}`} className={styles.device}>
                  {a.device}
                </Link>
              )}
              <span className={styles.title}>{a.title}</span>
              <span className={`${styles.state} ${styles[a.status] ?? ""}`}>
                {ALERT_STATUS_LABEL[a.status]}
              </span>
            </div>
            <div className={styles.meta}>
              {where(a) && <>{where(a)} · </>}
              <time dateTime={a.fired_at}>{formatDateTime(a.fired_at)}</time>
              {" · "}
              {a.status === "firing" ? "lleva " : "duró "}
              {formatDuration((end - Date.parse(a.fired_at)) / 1000)}
              {a.occurrences > 1 && ` · ${a.occurrences} anomalías agrupadas`}
            </div>
            <div className={styles.deliveries}>
              {latest.length === 0 ? (
                <span className="muted">Sin avisos: ningún canal configurado para esta regla.</span>
              ) : (
                latest.map((d) => <Delivery key={d.id} delivery={d} />)
              )}
            </div>
            {a.deliveries.length > 0 && <History deliveries={a.deliveries} />}
          </li>
        );
      })}
    </ul>
  );
}
