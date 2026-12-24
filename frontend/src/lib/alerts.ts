import type { Channel, DeliveryOut } from "../api/types";

/** The latest notice on each channel; cancelled ones never reached anyone. */
export function latestByChannel(deliveries: readonly DeliveryOut[]): DeliveryOut[] {
  const latest = new Map<Channel, DeliveryOut>();
  for (const d of deliveries) {
    if (d.status === "cancelled") continue;
    const seen = latest.get(d.channel);
    if (seen === undefined || d.id > seen.id) latest.set(d.channel, d);
  }
  return [...latest.values()].sort((a, b) => a.channel.localeCompare(b.channel));
}
