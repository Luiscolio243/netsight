import { useEffect, useState } from "react";
import { LiveClient, type LiveStatus } from "../api/live";
import { appendBatch, emptyBuffer, type LiveBuffer } from "./series";

/** Live points for one device while `enabled` (raw-resolution ranges only). */
export function useLive(device: string, enabled: boolean, spanMs: number) {
  const [buffer, setBuffer] = useState<LiveBuffer>(() => emptyBuffer(device));
  const [status, setStatus] = useState<LiveStatus>("offline");

  useEffect(() => {
    if (!enabled) return;
    const client = new LiveClient({
      onBatch: (batch) => {
        setBuffer((prev) =>
          appendBatch(
            prev.device === device ? prev : emptyBuffer(device),
            batch,
            Date.now() - spanMs,
          ),
        );
      },
      onStatus: setStatus,
    });
    client.subscribe([device]);
    client.start();
    return () => {
      client.stop();
    };
  }, [device, enabled, spanMs]);

  const current = buffer.device === device ? buffer : emptyBuffer(device);
  return { buffer: current, status: enabled ? status : ("offline" as const) };
}

/** Current time, updated every `intervalMs`. */
export function useNow(intervalMs: number): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const id = setInterval(() => {
      setNow(Date.now());
    }, intervalMs);
    return () => {
      clearInterval(id);
    };
  }, [intervalMs]);
  return now;
}
