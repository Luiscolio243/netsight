import { describe, expect, it } from "vitest";
import { isLiveRange, isRangeKey, rangeWindow, refetchInterval, spanOf } from "./range";

describe("ranges", () => {
  it("validates range keys from the URL", () => {
    expect(isRangeKey("24h")).toBe(true);
    expect(isRangeKey("2h")).toBe(false);
    expect(isRangeKey(null)).toBe(false);
  });

  it("computes windows ending now", () => {
    const now = 1_000_000_000;
    expect(rangeWindow("1h", now)).toEqual({ start: now - 3_600_000, end: now });
    expect(spanOf("7d")).toBe(7 * 86_400_000);
  });

  it("streams live points only at raw resolution", () => {
    expect(isLiveRange("1h")).toBe(true);
    expect(isLiveRange("6h")).toBe(true);
    expect(isLiveRange("24h")).toBe(false);
    expect(refetchInterval("1h")).toBe(60_000);
    expect(refetchInterval("30d")).toBe(300_000);
  });
});
