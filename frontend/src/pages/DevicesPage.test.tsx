import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderApp } from "../test/render";
import { API, server } from "../test/server";

const inventory = () => within(screen.getByRole("region", { name: "Inventario" }));

const rows = () =>
  within(screen.getByRole("table"))
    .getAllByRole("row")
    .slice(1)
    .map((row) => within(row).getAllByRole("cell")[0]?.textContent);

describe("devices overview", () => {
  it("summarises the fleet and lists every device", async () => {
    renderApp("/");
    expect(
      await within(await screen.findByRole("table")).findByRole("link", { name: "core-rtr-01" }),
    ).toBeInTheDocument();
    const tiles = within(screen.getByRole("region", { name: "Resumen de la red" }));
    expect(tiles.getByText("Dispositivos").previousSibling).toHaveTextContent("4");
    expect(tiles.getByText("Activo").previousSibling).toHaveTextContent("2");
    expect(tiles.getByText("Caído").previousSibling).toHaveTextContent("1");
    expect(tiles.getByText("Sin datos").previousSibling).toHaveTextContent("1");
    expect(tiles.getByText("Anomalías abiertas").previousSibling).toHaveTextContent("1");
    expect(rows()).toHaveLength(4);
    const core = inventory().getByRole("link", { name: "core-rtr-01" }).closest("tr");
    if (core === null) throw new Error("no row");
    expect(within(core).getByText("23.4 %")).toBeInTheDocument();
    expect(within(core).getByText("4.25 ms")).toBeInTheDocument();
    expect(within(core).getByText("Activo")).toBeInTheDocument();
  });

  it("filters by status and by name", async () => {
    renderApp("/");
    const user = userEvent.setup();
    await within(await screen.findByRole("table")).findByRole("link", { name: "core-rtr-01" });

    await user.click(screen.getByRole("button", { name: "Caído" }));
    expect(screen.getByRole("button", { name: "Caído" })).toHaveAttribute("aria-pressed", "true");
    expect(await inventory().findByRole("link", { name: "access-sw-03" })).toBeInTheDocument();
    await expect.poll(rows).toEqual(["access-sw-03"]);

    await user.click(screen.getByRole("button", { name: "Todos" }));
    await user.type(screen.getByRole("searchbox", { name: "Buscar dispositivos" }), "edge");
    await expect.poll(rows).toEqual(["edge-rtr-02 edge2"]);

    await user.clear(screen.getByRole("searchbox", { name: "Buscar dispositivos" }));
    await user.type(screen.getByRole("searchbox", { name: "Buscar dispositivos" }), "nothing");
    expect(
      await screen.findByText("Ningún dispositivo coincide con estos filtros."),
    ).toBeInTheDocument();
  });

  it("shows recent anomalies with a link to the device", async () => {
    renderApp("/");
    const recent = within(await screen.findByRole("region", { name: "Anomalías recientes" }));
    expect(await recent.findByText("Caída de enlace en Te0/0/1")).toBeInTheDocument();
    expect(recent.getByRole("link", { name: "core-rtr-01" })).toHaveAttribute(
      "href",
      "/devices/core-rtr-01",
    );
    expect(recent.getByText("Crítica")).toBeInTheDocument();
  });

  it("reports API errors", async () => {
    server.use(
      http.get(`${API}/devices`, () =>
        HttpResponse.json({ detail: "database unavailable" }, { status: 503 }),
      ),
      http.get(`${API}/anomalies`, () => new HttpResponse(null, { status: 500 })),
    );
    renderApp("/");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No se pudieron cargar los dispositivos: el servidor no está disponible.",
    );
    expect(await screen.findByText("No se pudieron cargar las anomalías.")).toBeInTheDocument();
  });

  it("shows a not-found page for unknown routes", async () => {
    renderApp("/nope");
    expect(await screen.findByText("Página no encontrada.")).toBeInTheDocument();
  });
});
