import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { anomaly } from "../test/fixtures";
import { AnomalyList } from "./AnomalyList";

const NOW = Date.parse("2026-12-19T12:00:00Z");

function show(...items: Parameters<typeof anomaly>[0][]) {
  render(
    <MemoryRouter>
      <AnomalyList anomalies={items.map((o, i) => anomaly({ id: i + 1, ...o }))} now={NOW} />
    </MemoryRouter>,
  );
}

describe("anomaly timeline", () => {
  it("names the kind, metric and interface in Spanish", () => {
    show({ kind: "link_down", metric: "if_oper_up", interface: "Te0/0/1" });
    expect(screen.getByText("Caída de enlace · estado del enlace · Te0/0/1")).toBeInTheDocument();
  });

  it("does not repeat a metric that says the same as the kind", () => {
    show({ kind: "packet_loss", metric: "probe_loss_pct", interface: null });
    expect(screen.getByText("Pérdida de paquetes")).toBeInTheDocument();
  });

  it("falls back to a generic name and shows ongoing anomalies", () => {
    show({ kind: null, metric: null, interface: null, ended_at: null, source: "detector" });
    expect(screen.getByText("Anomalía")).toBeInTheDocument();
    expect(screen.getByText("en curso")).toBeInTheDocument();
  });

  it("says when there is nothing to show", () => {
    show();
    expect(screen.getByText("Sin anomalías en este periodo.")).toBeInTheDocument();
  });
});
