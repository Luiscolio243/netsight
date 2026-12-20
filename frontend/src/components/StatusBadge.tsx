import type { DeviceStatus, Severity } from "../api/types";
import { SEVERITY_LABEL, STATUS_LABEL } from "../lib/labels";
import styles from "./StatusBadge.module.css";

const STATUS_ICON: Record<DeviceStatus, string> = { up: "✓", down: "✕", stale: "?" };
const SEVERITY_ICON: Record<Severity, string> = { critical: "!", warning: "▲", info: "i" };

/** Status colour always travels with an icon and a word, never alone. */
export function StatusBadge({ status }: { status: DeviceStatus }) {
  return (
    <span className={`${styles.badge} ${styles[status] ?? ""}`}>
      <span aria-hidden="true" className={styles.icon}>
        {STATUS_ICON[status]}
      </span>
      {STATUS_LABEL[status]}
    </span>
  );
}

export function SeverityBadge({ severity }: { severity: Severity }) {
  return (
    <span className={`${styles.badge} ${styles[severity] ?? ""}`}>
      <span aria-hidden="true" className={styles.icon}>
        {SEVERITY_ICON[severity]}
      </span>
      {SEVERITY_LABEL[severity]}
    </span>
  );
}
