import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderApp } from "../test/render";
import { API, server } from "../test/server";

const titles = () =>
  within(screen.getByRole("region", { name: /Historial|Activas|Resueltas/ }))
    .queryAllByRole("listitem")
    .map((li) => li.querySelector("span[class*='title']")?.textContent);

describe("alerts page", () => {
  it("is reachable from the header and lists every alert", async () => {
    renderApp("/");
    await userEvent.setup().click(await screen.findByRole("link", { name: "Alertas" }));
    expect(await screen.findByRole("heading", { name: "Alertas", level: 1 })).toBeInTheDocument();
    expect(await screen.findByText("Enlace Te0/0/1 caído")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("1 alerta activa, 1 críticas");
    expect(titles()).toEqual([
      "Enlace Te0/0/1 caído",
      "Tráfico de entrada en Gi1/0/1 por encima de lo normal",
    ]);
    expect(screen.getByRole("link", { name: "Alertas" })).toHaveAttribute("aria-current", "page");
  });

  it("filters by state and severity through the API", async () => {
    renderApp("/alerts");
    const user = userEvent.setup();
    await screen.findByText("Enlace Te0/0/1 caído");
    await user.click(screen.getByRole("button", { name: "Resueltas" }));
    await screen.findByRole("heading", { name: "Resueltas" });
    expect(await screen.findByText(/Tráfico de entrada en Gi1\/0\/1/)).toBeInTheDocument();
    expect(screen.queryByText("Enlace Te0/0/1 caído")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Crítica" }));
    expect(await screen.findByText("Sin alertas.")).toBeInTheDocument();
  });

  it("reports a failed load", async () => {
    server.use(
      http.get(`${API}/alerts`, () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
    );
    renderApp("/alerts");
    expect(await screen.findByRole("alert")).toHaveTextContent("No se pudieron cargar las alertas");
  });
});
