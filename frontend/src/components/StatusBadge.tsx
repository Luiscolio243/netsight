import type { DeviceStatus, Severity } from "../api/types";
import styles from "./StatusBadge.module.css";

const STATUS: Record<DeviceStatus, { icon: string; label: string }> = {
  up: { icon: "✓", label: "Up" },
  down: { icon: "✕", label: "Down" },
  stale: { icon: "?", label: "No data" },
};

const SEVERITY: Record<Severity, { icon: string; label: string }> = {
  critical: { icon: "!", label: "Critical" },
  warning: { icon: "▲", label: "Warning" },
  info: { icon: "i", label: "Info" },
};

/** Status colour always travels with an icon and a word, never alone. */
export function StatusBadge({ status }: { status: DeviceStatus }) {
  const { icon, label } = STATUS[status];
  return (
    <span className={`${styles.badge} ${styles[status] ?? ""}`}>
      <span aria-hidden="true" className={styles.icon}>
        {icon}
      </span>
      {label}
    </span>
  );
}

export function SeverityBadge({ severity }: { severity: Severity }) {
  const { icon, label } = SEVERITY[severity];
  return (
    <span className={`${styles.badge} ${styles[severity] ?? ""}`}>
      <span aria-hidden="true" className={styles.icon}>
        {icon}
      </span>
      {label}
    </span>
  );
}
