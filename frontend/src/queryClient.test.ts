import { describe, expect, it } from "vitest";
import { ApiError } from "./api/client";
import { makeQueryClient } from "./queryClient";

describe("query retries", () => {
  it("retries server and network errors twice, never client errors", () => {
    const retry = makeQueryClient().getDefaultOptions().queries?.retry as (
      count: number,
      error: Error,
    ) => boolean;
    expect(retry(0, new ApiError(404, "not found"))).toBe(false);
    expect(retry(0, new ApiError(422, "invalid"))).toBe(false);
    expect(retry(0, new ApiError(503, "unavailable"))).toBe(true);
    expect(retry(1, new TypeError("fetch failed"))).toBe(true);
    expect(retry(2, new TypeError("fetch failed"))).toBe(false);
  });
});
