import { LOCALE } from "./labels";

const NUMBER = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 1 });
const PRECISE = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 2 });

const BIT_UNITS = ["bit/s", "kbit/s", "Mbit/s", "Gbit/s", "Tbit/s"];

export function formatBits(bps: number): string {
  let value = Math.abs(bps);
  let unit = 0;
  while (value >= 1000 && unit < BIT_UNITS.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${bps < 0 ? "-" : ""}${(value < 10 ? PRECISE : NUMBER).format(value)} ${BIT_UNITS[unit] ?? ""}`;
}

/** Format a metric value with its unit (as reported by the API). */
export function formatValue(value: number | null | undefined, unit: string): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "–";
  switch (unit) {
    case "bit/s":
      return formatBits(value);
    case "%":
      return `${NUMBER.format(value)} %`;
    case "ms":
      return `${PRECISE.format(value)} ms`;
    case "bool":
      return value >= 0.5 ? "activo" : "caído";
    case "s":
      return formatDuration(value);
    case "1/s":
      return `${PRECISE.format(value)}/s`;
    default:
      return PRECISE.format(value);
  }
}

/** Compact axis tick for a unit (no unit suffix except where it carries the scale). */
export function formatTick(value: number, unit: string): string {
  if (unit === "bit/s") return formatBits(value).replace("bit/s", "").trim() || "0";
  if (unit === "bool") return value >= 0.5 ? "activo" : "caído";
  return NUMBER.format(value);
}

export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  const days = Math.floor(s / 86_400);
  const hours = Math.floor((s % 86_400) / 3600);
  const minutes = Math.floor((s % 3600) / 60);
  if (days > 0) return `${days} d ${hours} h`;
  if (hours > 0) return `${hours} h ${minutes} min`;
  if (minutes > 0) return `${minutes} min`;
  return `${s} s`;
}

export function formatRelative(iso: string | null, now: number): string {
  if (iso === null) return "nunca";
  const seconds = Math.round((now - Date.parse(iso)) / 1000);
  if (seconds < 5) return "justo ahora";
  return `hace ${formatDuration(seconds)}`;
}

const DATE_TIME = new Intl.DateTimeFormat(LOCALE, {
  day: "2-digit",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

/** "19 dic 14:05:09": day, short month and 24-hour time, in the browser's time zone. */
export function formatDateTime(value: string | number): string {
  const ms = typeof value === "number" ? value : Date.parse(value);
  const part = new Map(DATE_TIME.formatToParts(ms).map((p) => [p.type, p.value]));
  const at = (type: Intl.DateTimeFormatPartTypes) => part.get(type) ?? "";
  return `${at("day")} ${at("month")} ${at("hour")}:${at("minute")}:${at("second")}`;
}

const SECONDS = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 1 });

/** Latency of a notice: "1.3 s" under a minute, "2 min" above. */
export function formatLatency(seconds: number | null): string {
  if (seconds === null) return "–";
  if (seconds < 60) return `${SECONDS.format(seconds)} s`;
  return formatDuration(seconds);
}
