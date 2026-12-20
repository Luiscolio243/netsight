import type { MetricsResponse } from "../api/types";
import type { Line } from "../components/MetricChart";
import { findSeries, seriesKey, withLive, type LiveBuffer } from "./series";

export interface ChartSpec {
  title: string;
  unit: string;
  scope: "device" | "interface";
  lines: { metric: string; label: string }[];
  step?: boolean;
}

export const CHARTS: ChartSpec[] = [
  {
    title: "Tráfico",
    unit: "bit/s",
    scope: "interface",
    lines: [
      { metric: "if_in_bps", label: "Entrada" },
      { metric: "if_out_bps", label: "Salida" },
    ],
  },
  {
    title: "Utilización",
    unit: "%",
    scope: "interface",
    lines: [
      { metric: "if_in_util_pct", label: "Entrada" },
      { metric: "if_out_util_pct", label: "Salida" },
    ],
  },
  {
    title: "Estado del enlace",
    unit: "bool",
    scope: "interface",
    step: true,
    lines: [{ metric: "if_oper_up", label: "Estado operativo" }],
  },
  {
    title: "CPU y memoria",
    unit: "%",
    scope: "device",
    lines: [
      { metric: "cpu_pct", label: "CPU" },
      { metric: "mem_used_pct", label: "Memoria" },
    ],
  },
  {
    title: "Latencia",
    unit: "ms",
    scope: "device",
    lines: [
      { metric: "probe_rtt_ms", label: "RTT" },
      { metric: "probe_jitter_ms", label: "Jitter" },
    ],
  },
  {
    title: "Pérdida de paquetes",
    unit: "%",
    scope: "device",
    lines: [{ metric: "probe_loss_pct", label: "Pérdida" }],
  },
];

export function linesFor(
  spec: ChartSpec,
  data: MetricsResponse | undefined,
  live: LiveBuffer,
  iface: string | null,
): Line[] {
  const target = spec.scope === "interface" ? iface : null;
  return spec.lines.map(({ metric, label }) => ({
    label,
    points: withLive(
      findSeries(data?.series ?? [], metric, target),
      live.points.get(seriesKey(metric, target)),
    ),
  }));
}

/**
 * The average of a 0/1 series over a bucket is the fraction of time it was 1, so
 * bucketed link status is shown as availability in percent rather than up/down.
 */
export function asAvailability(spec: ChartSpec, lines: Line[]): [ChartSpec, Line[]] {
  return [
    { ...spec, title: "Disponibilidad del enlace", unit: "%", step: false },
    lines.map((l) => ({
      label: "Disponibilidad",
      points: { t: l.points.t, v: l.points.v.map((v) => v * 100) },
    })),
  ];
}

export function chartFor(
  base: ChartSpec,
  data: MetricsResponse | undefined,
  live: LiveBuffer,
  iface: string | null,
): [ChartSpec, Line[]] {
  const lines = linesFor(base, data, live, iface);
  const bucketed = data !== undefined && data.resolution !== "raw";
  return base.unit === "bool" && bucketed ? asAvailability(base, lines) : [base, lines];
}
