import { render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const instance = { setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() };
const init = vi.fn(() => instance);
vi.mock("echarts/core", () => ({ use: vi.fn(), init }));

const observers: { callback: () => void; disconnect: () => void }[] = [];

beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      readonly disconnect = vi.fn();
      readonly callback: () => void;
      constructor(callback: () => void) {
        this.callback = callback;
        observers.push(this);
      }
      observe() {
        return undefined;
      }
    },
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  observers.length = 0;
});

describe("EChart", () => {
  it("owns one chart instance for its lifetime", async () => {
    const { EChart } = await import("./EChart");
    const { rerender, unmount, getByRole } = render(
      <EChart option={{ a: 1 }} height={120} label="Traffic chart" />,
    );
    expect(getByRole("img", { name: "Traffic chart" })).toHaveStyle({ height: "120px" });
    expect(init).toHaveBeenCalledTimes(1);
    expect(instance.setOption).toHaveBeenLastCalledWith(
      { a: 1 },
      { notMerge: true, lazyUpdate: true },
    );

    rerender(<EChart option={{ a: 2 }} height={120} label="Traffic chart" />);
    expect(init).toHaveBeenCalledTimes(1);
    expect(instance.setOption).toHaveBeenLastCalledWith(
      { a: 2 },
      { notMerge: true, lazyUpdate: true },
    );

    observers[0]?.callback();
    expect(instance.resize).toHaveBeenCalled();

    unmount();
    expect(instance.dispose).toHaveBeenCalled();
    expect(observers[0]?.disconnect).toHaveBeenCalled();
  });
});
