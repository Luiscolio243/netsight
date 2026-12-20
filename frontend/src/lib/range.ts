const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

export const RANGES = [
  { key: "1h", label: "Última hora", span: HOUR },
  { key: "6h", label: "Últimas 6 horas", span: 6 * HOUR },
  { key: "24h", label: "Últimas 24 horas", span: DAY },
  { key: "7d", label: "Últimos 7 días", span: 7 * DAY },
  { key: "30d", label: "Últimos 30 días", span: 30 * DAY },
] as const;

export type RangeKey = (typeof RANGES)[number]["key"];

export const DEFAULT_RANGE: RangeKey = "1h";

export function isRangeKey(value: string | null): value is RangeKey {
  return RANGES.some((r) => r.key === value);
}

export function spanOf(key: RangeKey): number {
  const range = RANGES.find((r) => r.key === key);
  return range?.span ?? HOUR;
}

export interface Window {
  start: number;
  end: number;
}

/** The window [now - span, now] in epoch milliseconds. */
export function rangeWindow(key: RangeKey, now: number = Date.now()): Window {
  return { start: now - spanOf(key), end: now };
}

/** Ranges served at raw resolution (the API's auto rule): live points can be appended. */
export function isLiveRange(key: RangeKey): boolean {
  return spanOf(key) <= 6 * HOUR;
}

export function refetchInterval(key: RangeKey): number {
  return isLiveRange(key) ? MINUTE : 5 * MINUTE;
}
