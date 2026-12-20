import type { LiveBatch } from "../api/live";
import type { SeriesOut } from "../api/types";

export interface Points {
  t: number[];
  v: number[];
}

/** Live points per series key, for one device. */
export interface LiveBuffer {
  device: string;
  points: ReadonlyMap<string, Points>;
}

export const EMPTY_POINTS: Points = { t: [], v: [] };

export function seriesKey(metric: string, iface: string | null): string {
  return `${metric}|${iface ?? ""}`;
}

export function emptyBuffer(device: string): LiveBuffer {
  return { device, points: new Map() };
}

/** Append a live batch, dropping points older than `since` (epoch ms). */
export function appendBatch(buffer: LiveBuffer, batch: LiveBatch, since: number): LiveBuffer {
  if (batch.device !== buffer.device) return buffer;
  const points = new Map<string, Points>();
  for (const [key, p] of buffer.points) {
    const first = p.t.findIndex((t) => t >= since);
    if (first === -1) continue;
    points.set(key, first === 0 ? p : { t: p.t.slice(first), v: p.v.slice(first) });
  }
  if (batch.t >= since) {
    for (const sample of batch.samples) {
      const key = seriesKey(sample.metric, sample.interface);
      const current = points.get(key) ?? EMPTY_POINTS;
      const last = current.t.at(-1);
      if (last !== undefined && batch.t <= last) continue;
      points.set(key, { t: [...current.t, batch.t], v: [...current.v, sample.value] });
    }
  }
  return { device: buffer.device, points };
}

export function findSeries(
  series: readonly SeriesOut[],
  metric: string,
  iface: string | null,
): SeriesOut | undefined {
  return series.find((s) => s.metric === metric && s.interface === iface);
}

/** Fetched points followed by the live points newer than the last fetched one. */
export function withLive(series: SeriesOut | undefined, live: Points | undefined): Points {
  const base: Points = series ? { t: series.t, v: series.v } : EMPTY_POINTS;
  if (live === undefined || live.t.length === 0) return base;
  const last = base.t.at(-1) ?? Number.NEGATIVE_INFINITY;
  const first = live.t.findIndex((t) => t > last);
  if (first === -1) return base;
  return { t: [...base.t, ...live.t.slice(first)], v: [...base.v, ...live.v.slice(first)] };
}

export interface Stats {
  latest: number | null;
  min: number | null;
  max: number | null;
}

export function stats(points: Points): Stats {
  if (points.v.length === 0) return { latest: null, min: null, max: null };
  return {
    latest: points.v.at(-1) ?? null,
    min: Math.min(...points.v),
    max: Math.max(...points.v),
  };
}
