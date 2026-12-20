import { Link } from "react-router";
import type { AnomalyOut } from "../api/types";
import { formatDateTime, formatDuration } from "../lib/format";
import { kindLabel, metricLabel, sourceLabel } from "../lib/labels";
import { SeverityBadge } from "./StatusBadge";
import styles from "./AnomalyList.module.css";

interface Props {
  anomalies: readonly AnomalyOut[];
  showDevice?: boolean;
  /** Epoch ms used as the end of ongoing anomalies. */
  now: number;
}

function what(a: AnomalyOut): string {
  const kind = a.kind === null ? "Anomalía" : kindLabel(a.kind);
  const metric = a.metric === null ? null : metricLabel(a.metric);
  // "Pérdida de paquetes · pérdida de paquetes" says the same thing twice.
  const sameAsKind = metric?.toLowerCase() === kind.toLowerCase();
  return [kind, sameAsKind ? null : metric, a.interface].filter(Boolean).join(" · ");
}

/** Anomalies newest first, as a vertical timeline. */
export function AnomalyList({ anomalies, showDevice = false, now }: Props) {
  if (anomalies.length === 0) {
    return <p className={styles.empty}>Sin anomalías en este periodo.</p>;
  }
  return (
    <ol className={styles.list}>
      {anomalies.map((a) => {
        const start = Date.parse(a.started_at);
        const end = a.ended_at === null ? now : Date.parse(a.ended_at);
        return (
          <li key={a.id} className={`${styles.item} ${styles[a.severity] ?? ""}`}>
            <div className={styles.head}>
              <SeverityBadge severity={a.severity} />
              {showDevice && (
                <Link to={`/devices/${encodeURIComponent(a.device)}`} className={styles.device}>
                  {a.device}
                </Link>
              )}
              <span className={styles.what}>{what(a)}</span>
              {a.ended_at === null && <span className={styles.open}>en curso</span>}
            </div>
            <div className={styles.meta}>
              <time dateTime={a.started_at}>{formatDateTime(a.started_at)}</time>
              {" · "}
              {formatDuration((end - start) / 1000)}
              {a.source !== "detector" && ` · ${sourceLabel(a.source)}`}
            </div>
            <p className={styles.summary}>{a.summary}</p>
          </li>
        );
      })}
    </ol>
  );
}
