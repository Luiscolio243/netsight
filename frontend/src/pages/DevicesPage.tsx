import { useDeferredValue, useState } from "react";
import { Link } from "react-router";
import { useAnomalies, useDevices } from "../api/queries";
import type { DeviceStatus, DeviceSummary } from "../api/types";
import { AnomalyList } from "../components/AnomalyList";
import { StatusBadge } from "../components/StatusBadge";
import ui from "../components/ui.module.css";
import { formatRelative, formatValue } from "../lib/format";
import { useNow } from "../lib/useLive";
import styles from "./DevicesPage.module.css";

const FILTERS: { value: DeviceStatus | null; label: string }[] = [
  { value: null, label: "All" },
  { value: "up", label: "Up" },
  { value: "down", label: "Down" },
  { value: "stale", label: "No data" },
];

function Tile({ label, value }: { label: string; value: number | string }) {
  return (
    <div className={`${ui.card ?? ""} ${styles.tile}`}>
      <span className={styles.tileValue}>{value}</span>
      <span className={styles.tileLabel}>{label}</span>
    </div>
  );
}

function Row({ device, now }: { device: DeviceSummary; now: number }) {
  const href = `/devices/${encodeURIComponent(device.name)}`;
  return (
    <tr>
      <td>
        <Link to={href} className={styles.name}>
          {device.name}
        </Link>
        {device.sys_name && device.sys_name !== device.name && (
          <span className="muted"> {device.sys_name}</span>
        )}
      </td>
      <td>
        <StatusBadge status={device.status} />
      </td>
      <td className="num">{formatValue(device.cpu_pct, "%")}</td>
      <td className="num">{formatValue(device.mem_used_pct, "%")}</td>
      <td className="num">{formatValue(device.rtt_ms, "ms")}</td>
      <td className="num">{formatValue(device.loss_pct, "%")}</td>
      <td className="num">
        {device.interfaces_up}/{device.interfaces_total}
      </td>
      <td className="num">{device.open_anomalies}</td>
      <td className="muted">{formatRelative(device.polled_at, now)}</td>
    </tr>
  );
}

export function DevicesPage() {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<DeviceStatus | null>(null);
  const q = useDeferredValue(search.trim());
  const devices = useDevices(q, status);
  const all = useDevices("", null);
  const anomalies = useAnomalies(null, null, 10);
  const now = useNow(15_000);

  const fleet = all.data?.items ?? [];
  const count = (s: DeviceStatus) => fleet.filter((d) => d.status === s).length;
  const openAnomalies = fleet.reduce((sum, d) => sum + d.open_anomalies, 0);

  return (
    <div className={styles.page}>
      <div className={styles.titleRow}>
        <h1>Devices</h1>
        <span className="muted">Refreshes every 15 s</span>
      </div>

      <section className={styles.tiles} aria-label="Fleet summary">
        <Tile label="Devices" value={all.data ? fleet.length : "–"} />
        <Tile label="Up" value={all.data ? count("up") : "–"} />
        <Tile label="Down" value={all.data ? count("down") : "–"} />
        <Tile label="No data" value={all.data ? count("stale") : "–"} />
        <Tile label="Open anomalies" value={all.data ? openAnomalies : "–"} />
      </section>

      <div className={styles.columns}>
        <section className={ui.card} aria-labelledby="devices-heading">
          <div className={ui.cardHeader}>
            <h2 id="devices-heading">Inventory</h2>
          </div>
          <div className={ui.toolbar}>
            <input
              className={ui.input}
              type="search"
              placeholder="Search name or address"
              aria-label="Search devices"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
              }}
            />
            <div className={ui.segmented} role="group" aria-label="Filter by status">
              {FILTERS.map((f) => (
                <button
                  key={f.label}
                  type="button"
                  aria-pressed={status === f.value}
                  onClick={() => {
                    setStatus(f.value);
                  }}
                >
                  {f.label}
                </button>
              ))}
            </div>
          </div>
          {devices.isError ? (
            <p className={ui.error} role="alert">
              Could not load devices: {devices.error.message}
            </p>
          ) : (
            <div
              className={`${ui.tableWrap ?? ""} ${devices.isPlaceholderData ? (ui.stale ?? "") : ""}`}
            >
              <table className={ui.table}>
                <thead>
                  <tr>
                    <th>Device</th>
                    <th>Status</th>
                    <th className="num">CPU</th>
                    <th className="num">Memory</th>
                    <th className="num">RTT</th>
                    <th className="num">Loss</th>
                    <th className="num">Interfaces up</th>
                    <th className="num">Open anomalies</th>
                    <th>Last poll</th>
                  </tr>
                </thead>
                <tbody>
                  {devices.data?.items.map((d) => (
                    <Row key={d.name} device={d} now={now} />
                  ))}
                </tbody>
              </table>
              {devices.isPending && <p className={ui.empty}>Loading…</p>}
              {devices.data?.items.length === 0 && (
                <p className={ui.empty}>No devices match these filters.</p>
              )}
            </div>
          )}
        </section>

        <section className={ui.card} aria-labelledby="recent-heading">
          <div className={ui.cardHeader}>
            <h2 id="recent-heading">Recent anomalies</h2>
          </div>
          {anomalies.isError ? (
            <p className={ui.error}>Could not load anomalies.</p>
          ) : (
            <AnomalyList anomalies={anomalies.data?.items ?? []} showDevice now={now} />
          )}
        </section>
      </div>
    </div>
  );
}
