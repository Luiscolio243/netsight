import type { DeviceStatus, MetricsResponse, Severity, UserOut } from "../api/types";

/**
 * The dashboard speaks Spanish. Identifiers from the API (metric names, anomaly kinds,
 * severities) are translated here, in one place, so components never show raw codes.
 */
export const LOCALE = "es-MX";

export const STATUS_LABEL: Record<DeviceStatus, string> = {
  up: "Activo",
  down: "Caído",
  stale: "Sin datos",
};

export const SEVERITY_LABEL: Record<Severity, string> = {
  critical: "Crítica",
  warning: "Advertencia",
  info: "Informativa",
};

export const ROLE_LABEL: Record<UserOut["role"], string> = {
  admin: "administrador",
  viewer: "lector",
};

const KIND_LABEL: Record<string, string> = {
  link_down: "Caída de enlace",
  flapping: "Enlace intermitente",
  saturation: "Saturación",
  packet_loss: "Pérdida de paquetes",
  degradation: "Degradación",
  above_normal: "Por encima de lo normal",
  below_normal: "Por debajo de lo normal",
  link_state: "Estado del enlace anómalo",
};

const METRIC_LABEL: Record<string, string> = {
  if_in_bps: "tráfico de entrada",
  if_out_bps: "tráfico de salida",
  if_in_util_pct: "utilización de entrada",
  if_out_util_pct: "utilización de salida",
  if_in_errors_ps: "errores de entrada",
  if_out_errors_ps: "errores de salida",
  if_in_discards_ps: "descartes de entrada",
  if_out_discards_ps: "descartes de salida",
  if_oper_up: "estado del enlace",
  snmp_up: "respuesta SNMP",
  uptime_s: "tiempo activo",
  cpu_pct: "CPU",
  mem_used_pct: "memoria",
  probe_rtt_ms: "RTT",
  probe_jitter_ms: "jitter",
  probe_loss_pct: "pérdida de paquetes",
};

const SOURCE_LABEL: Record<string, string> = {
  detector: "detector",
  ground_truth: "falla simulada",
};

const RESOLUTION_LABEL: Record<MetricsResponse["resolution"], string> = {
  raw: "Datos crudos",
  "5m": "Promedios de 5 min",
  "1h": "Promedios de 1 h",
};

const SYSLOG_SEVERITIES = [
  "emergencia",
  "alerta",
  "crítico",
  "error",
  "advertencia",
  "aviso",
  "informativo",
  "depuración",
];

/** Unknown codes are shown as they come, so a new kind or metric is never hidden. */
export function kindLabel(kind: string): string {
  return KIND_LABEL[kind] ?? kind;
}

export function metricLabel(metric: string): string {
  return METRIC_LABEL[metric] ?? metric;
}

export function sourceLabel(source: string): string {
  return SOURCE_LABEL[source] ?? source;
}

export function resolutionLabel(resolution: MetricsResponse["resolution"]): string {
  return RESOLUTION_LABEL[resolution];
}

export function syslogSeverity(level: number | null): string {
  return level === null ? "desconocida" : (SYSLOG_SEVERITIES[level] ?? "desconocida");
}
