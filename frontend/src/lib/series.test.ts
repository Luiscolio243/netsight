import { describe, expect, it } from "vitest";
import type { LiveBatch } from "../api/live";
import { metrics } from "../test/fixtures";
import { appendBatch, emptyBuffer, findSeries, seriesKey, stats, withLive } from "./series";

const batch = (t: number, value: number, device = "r1"): LiveBatch => ({
  device,
  t,
  ingested_at_ms: t + 5,
  samples: [
    { metric: "cpu_pct", interface: null, value },
    { metric: "if_in_bps", interface: "eth0", value: value * 1000 },
  ],
});

describe("live buffer", () => {
  it("appends samples per series", () => {
    let buffer = emptyBuffer("r1");
    buffer = appendBatch(buffer, batch(1_000, 10), 0);
    buffer = appendBatch(buffer, batch(2_000, 20), 0);
    expect(buffer.points.get(seriesKey("cpu_pct", null))).toEqual({
      t: [1_000, 2_000],
      v: [10, 20],
    });
    expect(buffer.points.get("if_in_bps|eth0")?.v).toEqual([10_000, 20_000]);
  });

  it("ignores other devices, duplicates and old batches", () => {
    let buffer = appendBatch(emptyBuffer("r1"), batch(2_000, 20), 0);
    expect(appendBatch(buffer, batch(3_000, 30, "r2"), 0)).toBe(buffer);
    buffer = appendBatch(buffer, batch(2_000, 99), 0);
    expect(buffer.points.get("cpu_pct|")?.v).toEqual([20]);
    buffer = appendBatch(buffer, batch(500, 5), 1_000);
    expect(buffer.points.get("cpu_pct|")?.t).toEqual([2_000]);
  });

  it("trims points that left the window", () => {
    let buffer = emptyBuffer("r1");
    for (const t of [1_000, 2_000, 3_000]) buffer = appendBatch(buffer, batch(t, t), 0);
    buffer = appendBatch(buffer, batch(4_000, 4), 2_500);
    expect(buffer.points.get("cpu_pct|")?.t).toEqual([3_000, 4_000]);
    buffer = appendBatch(buffer, batch(10_000, 1), 9_000);
    expect(buffer.points.get("cpu_pct|")?.t).toEqual([10_000]);
  });
});

describe("merging fetched and live points", () => {
  const response = metrics();
  const cpu = findSeries(response.series, "cpu_pct", null);
  const last = cpu?.t.at(-1) ?? 0;

  it("finds series by metric and interface", () => {
    expect(cpu?.v).toEqual([20, 30]);
    expect(findSeries(response.series, "if_in_bps", "Te0/0/1")?.unit).toBe("bit/s");
    expect(findSeries(response.series, "if_in_bps", "Gi9")).toBeUndefined();
  });

  it("appends only live points newer than the fetched ones", () => {
    const live = { t: [last - 1, last, last + 10], v: [1, 2, 3] };
    expect(withLive(cpu, live)).toEqual({ t: [...(cpu?.t ?? []), last + 10], v: [20, 30, 3] });
    expect(withLive(cpu, { t: [last], v: [9] })).toEqual({ t: cpu?.t, v: cpu?.v });
    expect(withLive(cpu, undefined)).toEqual({ t: cpu?.t, v: cpu?.v });
  });

  it("uses live points alone when nothing was fetched", () => {
    expect(withLive(undefined, { t: [1], v: [2] })).toEqual({ t: [1], v: [2] });
    expect(withLive(undefined, undefined)).toEqual({ t: [], v: [] });
  });

  it("summarises points", () => {
    expect(stats({ t: [1, 2, 3], v: [5, 1, 3] })).toEqual({ latest: 3, min: 1, max: 5 });
    expect(stats({ t: [], v: [] })).toEqual({ latest: null, min: null, max: null });
  });
});
