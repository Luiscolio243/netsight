import { describe, expect, it } from "vitest";
import { anomaly } from "../test/fixtures";
import { anomalyMatches, bandsFor, timeSeriesOption } from "./chart";
import { DARK, LIGHT } from "./theme";

interface Option {
  color: string[];
  legend: { show?: boolean };
  yAxis: { min?: number; max?: unknown; interval?: number };
  series: { step: string | false; data: [number, number][]; markArea?: { data: unknown[] } }[];
  tooltip: { formatter: (p: unknown) => HTMLElement };
}

const series = [
  { name: "In", t: [1, 2], v: [10, 20] },
  { name: "Out", t: [1, 2], v: [5, 6] },
];

function build(overrides: Partial<Parameters<typeof timeSeriesOption>[0]> = {}): Option {
  return timeSeriesOption({
    series,
    unit: "bit/s",
    start: 0,
    end: 10,
    bands: [],
    theme: LIGHT,
    ...overrides,
  }) as unknown as Option;
}

describe("anomaly bands", () => {
  it("matches on metric, affected metrics and interface", () => {
    const a = anomaly({ metric: "cpu_pct", interface: null });
    expect(anomalyMatches(a, ["cpu_pct", "mem_used_pct"])).toBe(true);
    expect(anomalyMatches(a, ["probe_rtt_ms"])).toBe(false);
    const affected = anomaly({
      metric: "cpu_pct",
      details: { affected_metrics: ["probe_rtt_ms"] },
    });
    expect(anomalyMatches(affected, ["probe_rtt_ms"])).toBe(true);
    expect(anomalyMatches(anomaly({ metric: null }), ["anything"])).toBe(true);

    const link = anomaly({ metric: "if_oper_up", interface: "Te0/0/1" });
    expect(anomalyMatches(link, ["if_oper_up"], "Te0/0/1")).toBe(true);
    expect(anomalyMatches(link, ["if_oper_up"], "Te0/0/2")).toBe(false);
    expect(anomalyMatches(link, ["if_oper_up"])).toBe(true);
  });

  it("extends ongoing anomalies to now", () => {
    const ongoing = anomaly({ ended_at: null, kind: null });
    const [band] = bandsFor([ongoing], ["if_oper_up"], 123_456_789_000);
    expect(band?.end).toBe(123_456_789_000);
    expect(band?.label).toBe("estado del enlace");
    expect(band?.severity).toBe("critical");
  });
});

describe("timeSeriesOption", () => {
  it("assigns palette slots in order and keeps them per position", () => {
    const option = build();
    expect(option.color).toEqual([LIGHT.series[0], LIGHT.series[1]]);
    expect(build({ theme: DARK }).color[0]).toBe(DARK.series[0]);
  });

  it("shows a legend only for two or more series", () => {
    expect(build().legend.show).toBeUndefined();
    expect(build({ series: series.slice(0, 1) }).legend.show).toBe(false);
  });

  it("pairs timestamps with values", () => {
    expect(build().series[0]?.data).toEqual([
      [1, 10],
      [2, 20],
    ]);
  });

  it("draws boolean series as steps on a 0..1 axis", () => {
    const option = build({ unit: "bool", step: true, series: series.slice(0, 1) });
    expect(option.series[0]?.step).toBe("end");
    expect(option.yAxis).toMatchObject({ min: 0, max: 1, interval: 1 });
  });

  it("caps percent axes at 100 unless values exceed it", () => {
    const max = build({ unit: "%" }).yAxis.max as (v: { max: number }) => number;
    expect(max({ max: 40 })).toBe(100);
    expect(max({ max: 140 })).toBe(140);
  });

  it("shades anomalies on the first series only", () => {
    const option = build({
      bands: [{ start: 2, end: 2, severity: "warning", label: "saturation" }],
    });
    expect(option.series[0]?.markArea?.data).toHaveLength(1);
    expect(option.series[1]?.markArea).toBeUndefined();
  });

  it("builds the tooltip with text nodes, never HTML", () => {
    const option = build({ series: [{ name: "<img src=x onerror=alert(1)>", t: [1], v: [2e6] }] });
    const node = option.tooltip.formatter([
      { axisValue: Date.parse("2026-12-19T12:00:00Z"), seriesIndex: 0, value: [1, 2e6] },
    ]);
    expect(node.querySelector("img")).toBeNull();
    expect(node.textContent).toContain("<img src=x onerror=alert(1)>");
    expect(node.textContent).toContain("2 Mbit/s");
  });
});
