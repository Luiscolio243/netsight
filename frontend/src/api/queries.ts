import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { rangeWindow, refetchInterval, type RangeKey } from "../lib/range";
import { api, unwrap } from "./client";
import type { AlertStatus, DeviceStatus, Severity } from "./types";

/** Metrics shown on the device page, fetched in one request. */
export const DETAIL_METRICS = [
  "if_in_bps",
  "if_out_bps",
  "if_in_util_pct",
  "if_out_util_pct",
  "if_oper_up",
  "cpu_pct",
  "mem_used_pct",
  "probe_rtt_ms",
  "probe_jitter_ms",
  "probe_loss_pct",
] as const;

const OVERVIEW_REFRESH_MS = 15_000;

export const keys = {
  devices: (q: string, status: DeviceStatus | null) => ["devices", q, status] as const,
  device: (name: string) => ["device", name] as const,
  metrics: (name: string, range: RangeKey, iface: string | null) =>
    ["metrics", name, range, iface] as const,
  anomalies: (device: string | null, range: RangeKey | null) =>
    ["anomalies", device, range] as const,
  syslog: (device: string, range: RangeKey) => ["syslog", device, range] as const,
  alerts: (filters: AlertFilters) => ["alerts", filters] as const,
};

export interface AlertFilters {
  device?: string;
  status?: AlertStatus;
  severity?: Severity;
  limit?: number;
}

export function useDevices(q: string, status: DeviceStatus | null) {
  return useQuery({
    queryKey: keys.devices(q, status),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/devices", {
          params: { query: { limit: 500, ...(q ? { q } : {}), ...(status ? { status } : {}) } },
          signal,
        }),
      ),
    refetchInterval: OVERVIEW_REFRESH_MS,
    placeholderData: keepPreviousData,
  });
}

export function useDevice(name: string) {
  return useQuery({
    queryKey: keys.device(name),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/api/v1/devices/{name}", { params: { path: { name } }, signal })),
    refetchInterval: OVERVIEW_REFRESH_MS,
  });
}

export function useMetrics(name: string, range: RangeKey, iface: string | null, enabled = true) {
  return useQuery({
    queryKey: keys.metrics(name, range, iface),
    enabled,
    queryFn: async ({ signal }) => {
      const window = rangeWindow(range);
      return unwrap(
        await api.GET("/api/v1/devices/{name}/metrics", {
          params: {
            path: { name },
            query: {
              metric: [...DETAIL_METRICS],
              start: new Date(window.start).toISOString(),
              end: new Date(window.end).toISOString(),
              ...(iface ? { interface: iface } : {}),
            },
          },
          signal,
        }),
      );
    },
    refetchInterval: refetchInterval(range),
    placeholderData: keepPreviousData,
  });
}

export function useAnomalies(device: string | null, range: RangeKey | null, limit = 200) {
  return useQuery({
    queryKey: keys.anomalies(device, range),
    queryFn: async ({ signal }) => {
      const window = range ? rangeWindow(range) : null;
      return unwrap(
        await api.GET("/api/v1/anomalies", {
          params: {
            query: {
              limit,
              ...(device ? { device } : {}),
              ...(window
                ? {
                    start: new Date(window.start).toISOString(),
                    end: new Date(window.end).toISOString(),
                  }
                : {}),
            },
          },
          signal,
        }),
      );
    },
    refetchInterval: range ? refetchInterval(range) : OVERVIEW_REFRESH_MS,
    placeholderData: keepPreviousData,
  });
}

export function useSyslog(device: string, range: RangeKey) {
  return useQuery({
    queryKey: keys.syslog(device, range),
    queryFn: async ({ signal }) => {
      const window = rangeWindow(range);
      return unwrap(
        await api.GET("/api/v1/syslog", {
          params: {
            query: {
              device,
              limit: 100,
              start: new Date(window.start).toISOString(),
              end: new Date(window.end).toISOString(),
            },
          },
          signal,
        }),
      );
    },
    refetchInterval: refetchInterval(range),
    placeholderData: keepPreviousData,
  });
}

export function useAlerts(filters: AlertFilters) {
  return useQuery({
    queryKey: keys.alerts(filters),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/alerts", {
          params: {
            query: {
              limit: filters.limit ?? 100,
              ...(filters.device ? { device: filters.device } : {}),
              ...(filters.status ? { status: filters.status } : {}),
              ...(filters.severity ? { severity: [filters.severity] } : {}),
            },
          },
          signal,
        }),
      ),
    refetchInterval: OVERVIEW_REFRESH_MS,
    placeholderData: keepPreviousData,
  });
}
