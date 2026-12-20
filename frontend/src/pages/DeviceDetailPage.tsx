import { Link, useParams, useSearchParams } from "react-router";
import { ApiError } from "../api/client";
import { useAnomalies, useDevice, useMetrics, useSyslog } from "../api/queries";
import type { DeviceDetail, MetricsResponse, SyslogOut } from "../api/types";
import { AnomalyList } from "../components/AnomalyList";
import { MetricChart } from "../components/MetricChart";
import { StatusBadge } from "../components/StatusBadge";
import ui from "../components/ui.module.css";
import {
  formatBits,
  formatDateTime,
  formatDuration,
  formatRelative,
  formatValue,
  syslogSeverity,
} from "../lib/format";
import {
  DEFAULT_RANGE,
  isLiveRange,
  isRangeKey,
  RANGES,
  rangeWindow,
  spanOf,
  type RangeKey,
} from "../lib/range";
import { CHARTS, chartFor } from "../lib/deviceCharts";
import { useChartTheme } from "../lib/theme";
import { useLive, useNow } from "../lib/useLive";
import styles from "./DeviceDetailPage.module.css";

function Header({ device, now }: { device: DeviceDetail; now: number }) {
  return (
    <div className={styles.header}>
      <div className={styles.titleRow}>
        <h1>{device.name}</h1>
        <StatusBadge status={device.status} />
      </div>
      <dl className={styles.facts}>
        <div>
          <dt>Address</dt>
          <dd>{device.address ?? "–"}</dd>
        </div>
        <div>
          <dt>System</dt>
          <dd title={device.sys_descr ?? undefined}>{device.sys_name ?? "–"}</dd>
        </div>
        <div>
          <dt>Uptime</dt>
          <dd>{device.uptime_s === null ? "–" : formatDuration(device.uptime_s)}</dd>
        </div>
        <div>
          <dt>Last poll</dt>
          <dd>{formatRelative(device.polled_at, now)}</dd>
        </div>
        <div>
          <dt>Agent</dt>
          <dd>{device.agent ?? "–"}</dd>
        </div>
      </dl>
    </div>
  );
}

function Interfaces({ device }: { device: DeviceDetail }) {
  return (
    <section className={ui.card} aria-labelledby="ifaces-heading">
      <div className={ui.cardHeader}>
        <h2 id="ifaces-heading">Interfaces</h2>
      </div>
      <div className={ui.tableWrap}>
        <table className={ui.table}>
          <thead>
            <tr>
              <th>Interface</th>
              <th>Status</th>
              <th className="num">Speed</th>
              <th className="num">In</th>
              <th className="num">Out</th>
              <th className="num">In util.</th>
              <th className="num">Out util.</th>
            </tr>
          </thead>
          <tbody>
            {device.interfaces.map((i) => (
              <tr key={i.name}>
                <td>
                  {i.name}
                  {i.description && <span className="muted"> {i.description}</span>}
                </td>
                <td>
                  {i.oper_up === null ? (
                    <span className="muted">unknown</span>
                  ) : (
                    <StatusBadge status={i.oper_up ? "up" : "down"} />
                  )}
                </td>
                <td className="num">{i.speed_bps === null ? "–" : formatBits(i.speed_bps)}</td>
                <td className="num">{formatValue(i.in_bps, "bit/s")}</td>
                <td className="num">{formatValue(i.out_bps, "bit/s")}</td>
                <td className="num">{formatValue(i.in_util_pct, "%")}</td>
                <td className="num">{formatValue(i.out_util_pct, "%")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Syslog({ events, error }: { events: readonly SyslogOut[]; error: boolean }) {
  return (
    <section className={ui.card} aria-labelledby="syslog-heading">
      <div className={ui.cardHeader}>
        <h2 id="syslog-heading">Syslog</h2>
        <span className={ui.subtitle}>latest 100 in this period</span>
      </div>
      {error ? (
        <p className={ui.error}>Could not load syslog.</p>
      ) : events.length === 0 ? (
        <p className={ui.empty}>No syslog messages in this period.</p>
      ) : (
        <div className={`${ui.tableWrap ?? ""} ${styles.syslog}`}>
          <table className={ui.table}>
            <thead>
              <tr>
                <th>Time</th>
                <th>Severity</th>
                <th>App</th>
                <th>Message</th>
              </tr>
            </thead>
            <tbody>
              {events.map((e) => (
                <tr key={e.event_id}>
                  <td className="muted">{formatDateTime(e.ts)}</td>
                  <td>{syslogSeverity(e.severity)}</td>
                  <td>{e.app ?? "–"}</td>
                  <td className={styles.message}>{e.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

const LIVE_LABEL = { live: "Live", connecting: "Connecting…", offline: "Offline" } as const;

export function DeviceDetailPage() {
  const { name = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const rangeParam = params.get("range");
  const range: RangeKey = isRangeKey(rangeParam) ? rangeParam : DEFAULT_RANGE;
  const live = isLiveRange(range);

  const device = useDevice(name);
  const interfaces = device.data?.interfaces ?? [];
  const ifaceParam = params.get("iface");
  const iface = interfaces.some((i) => i.name === ifaceParam)
    ? ifaceParam
    : (interfaces[0]?.name ?? null);

  const metrics = useMetrics(name, range, iface, device.isSuccess);
  const anomalies = useAnomalies(name, range);
  const syslog = useSyslog(name, range);
  const stream = useLive(name, live, spanOf(range));
  const theme = useChartTheme();
  const now = useNow(live ? 5_000 : 60_000);

  if (device.isError) {
    const missing = device.error instanceof ApiError && device.error.status === 404;
    return (
      <div className="page-message" role="alert">
        <p>{missing ? `Device "${name}" not found.` : "Could not load this device."}</p>
        <Link to="/">Back to devices</Link>
      </div>
    );
  }
  if (device.data === undefined) {
    return (
      <p className="page-message" role="status">
        Loading…
      </p>
    );
  }

  const window = live ? rangeWindow(range, now) : fetchedWindow(metrics.data, range, now);
  const update = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    next.set(key, value);
    setParams(next, { replace: true });
  };

  return (
    <div className={styles.page}>
      <Link to="/" className={styles.back}>
        ← Devices
      </Link>
      <Header device={device.data} now={now} />

      <div className={ui.toolbar}>
        <div className={ui.segmented} role="group" aria-label="Time range">
          {RANGES.map((r) => (
            <button
              key={r.key}
              type="button"
              aria-pressed={r.key === range}
              title={r.label}
              onClick={() => {
                update("range", r.key);
              }}
            >
              {r.key}
            </button>
          ))}
        </div>
        {interfaces.length > 0 && (
          <label className={styles.ifaceLabel}>
            Interface
            <select
              className={ui.select}
              value={iface ?? ""}
              onChange={(e) => {
                update("iface", e.target.value);
              }}
            >
              {interfaces.map((i) => (
                <option key={i.name} value={i.name}>
                  {i.name}
                </option>
              ))}
            </select>
          </label>
        )}
        {live ? (
          <span className={`${styles.liveStatus} ${styles[stream.status] ?? ""}`} role="status">
            {LIVE_LABEL[stream.status]}
          </span>
        ) : (
          <span className={styles.refresh}>
            {metrics.data?.resolution ?? "…"} buckets, refreshes every 5 min
          </span>
        )}
      </div>

      {metrics.isError && (
        <p className={ui.error} role="alert">
          Could not load metrics: {metrics.error.message}
        </p>
      )}

      <div className={styles.charts}>
        {CHARTS.map((base) => {
          const [spec, lines] = chartFor(base, metrics.data, stream.buffer, iface);
          return (
            <MetricChart
              key={base.title}
              title={spec.scope === "interface" && iface ? `${spec.title} · ${iface}` : spec.title}
              unit={spec.unit}
              lines={lines}
              metrics={spec.lines.map((l) => l.metric)}
              start={window.start}
              end={window.end}
              anomalies={anomalies.data?.items ?? []}
              theme={theme}
              iface={spec.scope === "interface" ? iface : undefined}
              step={spec.step ?? false}
              stale={metrics.isPlaceholderData}
            />
          );
        })}
      </div>

      <div className={styles.columns}>
        <section className={ui.card} aria-labelledby="timeline-heading">
          <div className={ui.cardHeader}>
            <h2 id="timeline-heading">Anomaly timeline</h2>
            <span className={ui.subtitle}>
              {RANGES.find((r) => r.key === range)?.label ?? range}
            </span>
          </div>
          {anomalies.isError ? (
            <p className={ui.error}>Could not load anomalies.</p>
          ) : (
            <AnomalyList anomalies={anomalies.data?.items ?? []} now={now} />
          )}
        </section>
        <Interfaces device={device.data} />
      </div>

      <Syslog events={syslog.data?.items ?? []} error={syslog.isError} />
    </div>
  );
}

function fetchedWindow(data: MetricsResponse | undefined, range: RangeKey, now: number) {
  if (data === undefined) return rangeWindow(range, now);
  return { start: Date.parse(data.start), end: Date.parse(data.end) };
}
