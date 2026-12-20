import { describe, expect, it } from "vitest";
import { metrics } from "../test/fixtures";
import { CHARTS, chartFor } from "./deviceCharts";
import { emptyBuffer } from "./series";

const linkStatus = CHARTS.find((c) => c.unit === "bool");
const traffic = CHARTS.find((c) => c.title === "Tráfico");

describe("device charts", () => {
  it("never mixes units on one chart", () => {
    for (const chart of CHARTS) expect(chart.lines.length).toBeLessThanOrEqual(2);
  });

  it("takes interface series for the selected interface", () => {
    if (traffic === undefined) throw new Error("no traffic chart");
    const [, lines] = chartFor(traffic, metrics(), emptyBuffer("core-rtr-01"), "Te0/0/1");
    expect(lines.map((l) => l.label)).toEqual(["Entrada", "Salida"]);
    expect(lines[0]?.points.v).toEqual([1.0e9, 1.2e9]);
    const [, other] = chartFor(traffic, metrics(), emptyBuffer("core-rtr-01"), "Gi9");
    expect(other[0]?.points.t).toEqual([]);
  });

  it("shows bucketed link status as availability in percent", () => {
    if (linkStatus === undefined) throw new Error("no link chart");
    const [rawSpec, rawLines] = chartFor(linkStatus, metrics("raw"), emptyBuffer("x"), "Te0/0/1");
    expect(rawSpec.unit).toBe("bool");
    expect(rawLines[0]?.points.v).toEqual([1, 0.5]);

    const [spec, lines] = chartFor(linkStatus, metrics("1h"), emptyBuffer("x"), "Te0/0/1");
    expect(spec).toMatchObject({ title: "Disponibilidad del enlace", unit: "%", step: false });
    expect(lines[0]).toMatchObject({ label: "Disponibilidad", points: { v: [100, 50] } });
  });

  it("merges live points into the fetched series", () => {
    const cpu = CHARTS.find((c) => c.title === "CPU y memoria");
    if (cpu === undefined) throw new Error("no cpu chart");
    const buffer = {
      device: "core-rtr-01",
      points: new Map([["cpu_pct|", { t: [Date.parse("2030-01-01T00:00:00Z")], v: [77] }]]),
    };
    const [, lines] = chartFor(cpu, metrics(), buffer, null);
    expect(lines[0]?.points.v).toEqual([20, 30, 77]);
  });
});
