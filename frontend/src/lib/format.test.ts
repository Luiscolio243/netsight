import { describe, expect, it } from "vitest";
import {
  formatBits,
  formatDateTime,
  formatDuration,
  formatRelative,
  formatTick,
  formatValue,
  syslogSeverity,
} from "./format";

describe("formatBits", () => {
  it("scales to the largest unit below 1000", () => {
    expect(formatBits(0)).toBe("0 bit/s");
    expect(formatBits(999)).toBe("999 bit/s");
    expect(formatBits(1_500)).toBe("1.5 kbit/s");
    expect(formatBits(1_234_567_890)).toBe("1.23 Gbit/s");
    expect(formatBits(250e12)).toBe("250 Tbit/s");
    expect(formatBits(-2_000)).toBe("-2 kbit/s");
  });
});

describe("formatValue", () => {
  it("formats each unit", () => {
    expect(formatValue(12.345, "%")).toBe("12.3 %");
    expect(formatValue(4.256, "ms")).toBe("4.26 ms");
    expect(formatValue(1, "bool")).toBe("up");
    expect(formatValue(0, "bool")).toBe("down");
    expect(formatValue(3_700, "s")).toBe("1 h 1 min");
    expect(formatValue(0.5, "1/s")).toBe("0.5/s");
    expect(formatValue(2e6, "bit/s")).toBe("2 Mbit/s");
    expect(formatValue(7.891, "")).toBe("7.89");
  });

  it("shows a dash for missing values", () => {
    expect(formatValue(null, "%")).toBe("–");
    expect(formatValue(undefined, "%")).toBe("–");
    expect(formatValue(Number.NaN, "%")).toBe("–");
  });
});

describe("formatTick", () => {
  it("keeps axis labels short", () => {
    expect(formatTick(2_500_000_000, "bit/s")).toBe("2.5 G");
    expect(formatTick(0, "bit/s")).toBe("0");
    expect(formatTick(1, "bool")).toBe("up");
    expect(formatTick(40, "%")).toBe("40");
  });
});

describe("durations and times", () => {
  it("formats durations at the coarsest useful unit", () => {
    expect(formatDuration(42)).toBe("42 s");
    expect(formatDuration(125)).toBe("2 min");
    expect(formatDuration(7_260)).toBe("2 h 1 min");
    expect(formatDuration(90_061)).toBe("1 d 1 h");
    expect(formatDuration(-5)).toBe("0 s");
  });

  it("formats relative times", () => {
    const now = Date.parse("2026-12-19T12:00:00Z");
    expect(formatRelative(null, now)).toBe("never");
    expect(formatRelative("2026-12-19T11:59:58Z", now)).toBe("just now");
    expect(formatRelative("2026-12-19T11:58:00Z", now)).toBe("2 min ago");
  });

  it("formats absolute times from strings and numbers alike", () => {
    const value = "2026-12-19T12:00:00Z";
    expect(formatDateTime(value)).toBe(formatDateTime(Date.parse(value)));
    expect(formatDateTime(value)).toMatch(/19 Dec/);
  });

  it("names syslog severities", () => {
    expect(syslogSeverity(0)).toBe("emergency");
    expect(syslogSeverity(3)).toBe("error");
    expect(syslogSeverity(7)).toBe("debug");
    expect(syslogSeverity(null)).toBe("unknown");
    expect(syslogSeverity(9)).toBe("unknown");
  });
});
