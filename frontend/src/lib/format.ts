const NUMBER = new Intl.NumberFormat("en", { maximumFractionDigits: 1 });
const PRECISE = new Intl.NumberFormat("en", { maximumFractionDigits: 2 });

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
      return value >= 0.5 ? "up" : "down";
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
  if (unit === "bool") return value >= 0.5 ? "up" : "down";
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
  if (iso === null) return "never";
  const seconds = Math.round((now - Date.parse(iso)) / 1000);
  if (seconds < 5) return "just now";
  return `${formatDuration(seconds)} ago`;
}

const DATE_TIME = new Intl.DateTimeFormat("en-GB", {
  day: "2-digit",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

export function formatDateTime(value: string | number): string {
  return DATE_TIME.format(typeof value === "number" ? value : Date.parse(value));
}

const SYSLOG_SEVERITIES = [
  "emergency",
  "alert",
  "critical",
  "error",
  "warning",
  "notice",
  "info",
  "debug",
];

export function syslogSeverity(level: number | null): string {
  return level === null ? "unknown" : (SYSLOG_SEVERITIES[level] ?? "unknown");
}
