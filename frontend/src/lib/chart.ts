import type { EChartsCoreOption } from "echarts/core";
import type { AnomalyOut, Severity } from "../api/types";
import { formatDateTime, formatTick, formatValue } from "./format";
import { kindLabel, metricLabel } from "./labels";
import type { ChartTheme } from "./theme";

export interface ChartSeries {
  name: string;
  t: number[];
  v: number[];
}

export interface Band {
  start: number;
  end: number;
  severity: Severity;
  label: string;
}

/**
 * Whether an anomaly belongs on a chart of these metrics. `iface` is the interface an
 * interface chart shows; an anomaly on another interface is left off it.
 */
export function anomalyMatches(
  anomaly: AnomalyOut,
  metrics: readonly string[],
  iface?: string | null,
): boolean {
  if (iface !== undefined && anomaly.interface !== null && anomaly.interface !== iface) {
    return false;
  }
  if (anomaly.metric === null) return true;
  if (metrics.includes(anomaly.metric)) return true;
  const affected = anomaly.details.affected_metrics;
  return Array.isArray(affected) && affected.some((m) => metrics.includes(String(m)));
}

export function bandsFor(
  anomalies: readonly AnomalyOut[],
  metrics: readonly string[],
  now: number,
  iface?: string | null,
): Band[] {
  return anomalies
    .filter((a) => anomalyMatches(a, metrics, iface))
    .map((a) => ({
      start: Date.parse(a.started_at),
      end: a.ended_at === null ? now : Date.parse(a.ended_at),
      severity: a.severity,
      label:
        a.kind !== null
          ? kindLabel(a.kind)
          : a.metric !== null
            ? metricLabel(a.metric)
            : "Anomalía",
    }));
}

function severityColor(theme: ChartTheme, severity: Severity): string {
  if (severity === "critical") return theme.status.critical;
  if (severity === "warning") return theme.status.warning;
  return theme.status.neutral;
}

function tooltipNode(
  axisValue: number,
  rows: { name: string; color: string; value: number }[],
  unit: string,
  theme: ChartTheme,
): HTMLElement {
  // Built with textContent: series names come from the API (untrusted).
  const root = document.createElement("div");
  root.style.cssText = `font: 12px system-ui, sans-serif; color: ${theme.textPrimary}`;
  const title = document.createElement("div");
  title.textContent = formatDateTime(axisValue);
  title.style.cssText = `color: ${theme.textSecondary}; margin-bottom: 4px`;
  root.append(title);
  for (const row of rows) {
    const line = document.createElement("div");
    line.style.cssText = "display: flex; align-items: center; gap: 8px";
    const key = document.createElement("span");
    key.style.cssText = `display: inline-block; width: 12px; height: 2px; background: ${row.color}`;
    const value = document.createElement("strong");
    value.textContent = formatValue(row.value, unit);
    const name = document.createElement("span");
    name.textContent = row.name;
    name.style.color = theme.textSecondary;
    line.append(key, value, name);
    root.append(line);
  }
  return root;
}

interface AxisParam {
  axisValue: number;
  seriesIndex: number;
  value: [number, number];
}

export interface TimeSeriesOptions {
  series: readonly ChartSeries[];
  unit: string;
  start: number;
  end: number;
  bands: readonly Band[];
  theme: ChartTheme;
  step?: boolean;
}

/** ECharts option for a time-series line chart (pure, so it is unit-tested). */
export function timeSeriesOption(o: TimeSeriesOptions): EChartsCoreOption {
  const colors = o.series.map((_, i) => o.theme.series[i % o.theme.series.length] ?? "#888");
  const isBool = o.unit === "bool";
  const markArea = {
    silent: true,
    data: o.bands.map((b) => [
      {
        xAxis: b.start,
        name: b.label,
        itemStyle: { color: severityColor(o.theme, b.severity), opacity: 0.14 },
      },
      { xAxis: Math.max(b.end, b.start + 1000) },
    ]),
    label: { show: false },
  };
  return {
    animation: false,
    backgroundColor: "transparent",
    color: colors,
    grid: { left: 8, right: 16, top: o.series.length > 1 ? 32 : 12, bottom: 8, containLabel: true },
    legend:
      o.series.length > 1
        ? {
            top: 0,
            left: 0,
            icon: "path://M0,4 L16,4 L16,6 L0,6 Z",
            itemWidth: 16,
            itemHeight: 6,
            textStyle: { color: o.theme.textSecondary, fontSize: 12 },
          }
        : { show: false },
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "line", lineStyle: { color: o.theme.axis, width: 1 } },
      backgroundColor: o.theme.surface,
      borderColor: o.theme.grid,
      formatter: (params: AxisParam[] | AxisParam) => {
        const list = Array.isArray(params) ? params : [params];
        const first = list[0];
        return tooltipNode(
          first?.axisValue ?? 0,
          list.map((p) => ({
            name: o.series[p.seriesIndex]?.name ?? "",
            color: colors[p.seriesIndex] ?? "#888",
            value: p.value[1],
          })),
          o.unit,
          o.theme,
        );
      },
    },
    xAxis: {
      type: "time",
      min: o.start,
      max: o.end,
      axisLine: { lineStyle: { color: o.theme.axis } },
      axisTick: { show: false },
      axisLabel: { color: o.theme.textSecondary, hideOverlap: true },
      splitLine: { show: false },
    },
    yAxis: {
      type: "value",
      min: isBool ? 0 : undefined,
      max: isBool ? 1 : o.unit === "%" ? (v: { max: number }) => Math.max(100, v.max) : undefined,
      interval: isBool ? 1 : undefined,
      axisLabel: {
        color: o.theme.textSecondary,
        formatter: (value: number) => formatTick(value, o.unit),
      },
      splitLine: { lineStyle: { color: o.theme.grid, width: 1, type: "solid" } },
    },
    series: o.series.map((s, i) => ({
      name: s.name,
      type: "line",
      step: o.step ? "end" : false,
      showSymbol: false,
      symbolSize: 8,
      lineStyle: { width: 2, cap: "round", join: "round" },
      emphasis: { disabled: true },
      data: s.t.map((t, j) => [t, s.v[j]]),
      markArea: i === 0 ? markArea : undefined,
    })),
  };
}
