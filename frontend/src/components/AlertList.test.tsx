import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { latestByChannel } from "../lib/alerts";
import { alert, delivery } from "../test/fixtures";
import { AlertList } from "./AlertList";

const NOW = Date.parse("2026-12-19T12:00:00Z");

function show(...items: Parameters<typeof alert>[0][]) {
  render(
    <MemoryRouter>
      <AlertList alerts={items.map((o, i) => alert({ id: i + 1, ...o }))} showDevice now={NOW} />
    </MemoryRouter>,
  );
}

describe("alert list", () => {
  it("says what, where, since when and what reached each channel", () => {
    show({});
    const item = within(screen.getByRole("listitem"));
    expect(item.getByText("Crítica")).toBeInTheDocument();
    expect(item.getByRole("link", { name: "core-rtr-01" })).toHaveAttribute(
      "href",
      "/devices/core-rtr-01",
    );
    expect(item.getByText("Enlace Te0/0/1 caído")).toBeInTheDocument();
    expect(item.getByText("Activa")).toBeInTheDocument();
    expect(item.getByText(/Te0\/0\/1 · estado del enlace/)).toHaveTextContent("lleva 5 min");
    expect(item.getByText("Telegram: enviado en 1.3 s")).toBeInTheDocument();
    const email = item.getByText("Correo: pendiente (intento 2)");
    expect(email.closest("[title]")).toHaveAttribute("title", "smtp: SMTPConnectError");
  });

  it("shows grouped flaps, duration and the full delivery history", async () => {
    show({
      status: "resolved",
      resolved_at: new Date(NOW - 60_000).toISOString(),
      occurrences: 4,
      deliveries: [
        delivery({ id: 1, channel: "email" }),
        delivery({ id: 2, channel: "email", kind: "resolved", status: "cancelled" }),
        delivery({ id: 3, channel: "email", kind: "resolved", latency_s: null }),
      ],
    });
    expect(screen.getByText("Resuelta", { selector: "span" })).toBeInTheDocument();
    expect(screen.getByText(/duró 4 min · 4 anomalías agrupadas/)).toBeInTheDocument();
    // The latest notice per channel; a resolution has no alert latency.
    expect(screen.getByText("Correo: enviado")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByText("Historial de avisos (3)"));
    const rows = within(screen.getByRole("table")).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getAllByRole("cell")[0]?.textContent)).toEqual([
      "Aviso inicial",
      "Resuelta",
      "Resuelta",
    ]);
    const cancelled = rows[1];
    if (cancelled === undefined) throw new Error("no row");
    expect(within(cancelled).getByText("Cancelado")).toBeInTheDocument();
  });

  it("explains an alert nobody was told about", () => {
    show({ channels: [], deliveries: [] });
    expect(
      screen.getByText("Sin avisos: ningún canal configurado para esta regla."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Historial de avisos/)).not.toBeInTheDocument();
  });

  it("says when there is nothing to show", () => {
    show();
    expect(screen.getByText("Sin alertas.")).toBeInTheDocument();
  });
});

describe("latest delivery per channel", () => {
  it("skips cancelled notices and keeps the newest", () => {
    const latest = latestByChannel([
      delivery({ id: 1, channel: "telegram" }),
      delivery({ id: 4, channel: "telegram", kind: "resolved", status: "cancelled" }),
      delivery({ id: 2, channel: "email", status: "failed" }),
      delivery({ id: 3, channel: "email" }),
    ]);
    expect(latest.map((d) => [d.channel, d.id])).toEqual([
      ["email", 3],
      ["telegram", 1],
    ]);
  });
});
