import type {
  AlertOut,
  DeliveryOut,
  AnomalyOut,
  DeviceDetail,
  DeviceSummary,
  MetricsResponse,
  SyslogOut,
  UserOut,
} from "../api/types";

export const NOW = Date.parse("2026-12-19T12:00:00Z");
const iso = (offsetS: number) => new Date(NOW + offsetS * 1000).toISOString();

export const admin: UserOut = {
  id: 1,
  username: "admin",
  role: "admin",
  is_active: true,
  created_at: iso(-86_400),
  last_login_at: null,
};

export function summary(overrides: Partial<DeviceSummary> = {}): DeviceSummary {
  const name = overrides.name ?? "core-rtr-01";
  return {
    name,
    address: "10.0.0.1",
    sys_name: name,
    status: "up",
    polled_at: iso(-10),
    last_seen: iso(-10),
    cpu_pct: 23.4,
    mem_used_pct: 51.2,
    rtt_ms: 4.25,
    loss_pct: 0,
    interfaces_up: 4,
    interfaces_total: 4,
    open_anomalies: 0,
    ...overrides,
  };
}

export const devices: DeviceSummary[] = [
  summary(),
  summary({
    name: "edge-rtr-02",
    address: "10.0.0.2",
    sys_name: "edge2",
    open_anomalies: 1,
    cpu_pct: 61,
    rtt_ms: 9,
  }),
  summary({
    name: "access-sw-03",
    address: "10.0.0.3",
    status: "down",
    cpu_pct: null,
    mem_used_pct: null,
    interfaces_up: 0,
  }),
  summary({ name: "dist-sw-04", status: "stale", polled_at: null, cpu_pct: 7 }),
];

export function detail(overrides: Partial<DeviceDetail> = {}): DeviceDetail {
  return {
    ...summary(),
    sys_descr: "Simulated router",
    agent: "edge-sim-01",
    first_seen: iso(-7 * 86_400),
    uptime_s: 90_061,
    interfaces: [
      {
        name: "Te0/0/1",
        if_index: 1,
        description: "uplink",
        speed_bps: 10_000_000_000,
        oper_up: true,
        in_bps: 1.2e9,
        out_bps: 1.1e9,
        in_util_pct: 12,
        out_util_pct: 11,
      },
      {
        name: "Te0/0/2",
        if_index: 2,
        description: null,
        speed_bps: 10_000_000_000,
        oper_up: false,
        in_bps: 0,
        out_bps: 0,
        in_util_pct: 0,
        out_util_pct: 0,
      },
    ],
    ...overrides,
  };
}

export function metrics(
  resolution: MetricsResponse["resolution"] = "raw",
  iface = "Te0/0/1",
): MetricsResponse {
  const t = [NOW - 120_000, NOW - 60_000];
  const series = (metric: string, unit: string, v: number[], onIface = false) => ({
    metric,
    interface: onIface ? iface : null,
    unit,
    t,
    v,
    min: resolution === "raw" ? null : v,
    max: resolution === "raw" ? null : v,
  });
  return {
    device: "core-rtr-01",
    resolution,
    start: new Date(NOW - 3_600_000).toISOString(),
    end: new Date(NOW).toISOString(),
    series: [
      series("if_in_bps", "bit/s", [1.0e9, 1.2e9], true),
      series("if_out_bps", "bit/s", [0.9e9, 1.1e9], true),
      series("if_oper_up", "bool", [1, 0.5], true),
      series("cpu_pct", "%", [20, 30]),
      series("mem_used_pct", "%", [50, 51]),
      series("probe_rtt_ms", "ms", [4, 5]),
    ],
  };
}

export function anomaly(overrides: Partial<AnomalyOut> = {}): AnomalyOut {
  return {
    id: 1,
    device: "core-rtr-01",
    interface: "Te0/0/1",
    metric: "if_oper_up",
    kind: "link_down",
    source: "ground_truth",
    severity: "critical",
    score: null,
    started_at: iso(-600),
    ended_at: iso(-300),
    detected_at: iso(-600),
    summary: "Caída de enlace en Te0/0/1",
    details: {},
    ...overrides,
  };
}

export const syslogEvents: SyslogOut[] = [
  {
    event_id: "6f1f8f3c-8a8c-4c8e-9a43-0f3f0b8f0a01",
    ts: iso(-30),
    received_at: iso(-30),
    device: "core-rtr-01",
    source_ip: "10.0.0.1",
    facility: 23,
    severity: 3,
    hostname: "core-rtr-01",
    app: "LINK",
    message: "Interface Te0/0/2 changed state to down",
  },
];

export function delivery(overrides: Partial<DeliveryOut> = {}): DeliveryOut {
  return {
    id: 1,
    kind: "fired",
    channel: "telegram",
    status: "sent",
    attempts: 1,
    created_at: iso(-300),
    notified_at: iso(-299),
    latency_s: 1.34,
    error: null,
    ...overrides,
  };
}

export function alert(overrides: Partial<AlertOut> = {}): AlertOut {
  return {
    id: 1,
    anomaly_id: 1,
    device: "core-rtr-01",
    interface: "Te0/0/1",
    metric: "if_oper_up",
    kind: "link_state",
    rule: "criticas",
    severity: "critical",
    status: "firing",
    title: "Enlace Te0/0/1 caído",
    message: "Enlace Te0/0/1 caído: su estado cambió de forma anómala",
    occurrences: 1,
    channels: ["email", "telegram"],
    fired_at: iso(-300),
    resolved_at: null,
    deliveries: [
      delivery(),
      delivery({
        id: 2,
        channel: "email",
        status: "pending",
        attempts: 2,
        notified_at: null,
        latency_s: null,
        error: "smtp: SMTPConnectError",
      }),
    ],
    ...overrides,
  };
}

export const alerts: AlertOut[] = [
  alert(),
  alert({
    id: 2,
    device: "edge-sw-02",
    interface: "Gi1/0/1",
    metric: "if_in_bps",
    kind: "above_normal",
    rule: "advertencias",
    severity: "warning",
    status: "resolved",
    title: "Tráfico de entrada en Gi1/0/1 por encima de lo normal",
    occurrences: 3,
    channels: ["email"],
    fired_at: iso(-7200),
    resolved_at: iso(-6600),
    deliveries: [
      delivery({ id: 3, channel: "email", latency_s: 2.1 }),
      delivery({ id: 4, channel: "email", kind: "resolved", latency_s: null }),
    ],
  }),
];
