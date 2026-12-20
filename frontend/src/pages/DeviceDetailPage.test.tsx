import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { renderApp } from "../test/render";
import { API, liveLink, server } from "../test/server";

vi.mock("../components/EChart", () => ({
  EChart: ({ label }: { label: string }) => <div role="img" aria-label={label} />,
}));

const chart = (name: string) => screen.findByRole("region", { name });

/** The "Último" (latest) cell of a series in a chart's stats table. */
function latest(region: HTMLElement, series: string) {
  const row = within(region).getByRole("rowheader", { name: series }).closest("tr");
  if (row === null) throw new Error(`no row for ${series}`);
  return within(row).getAllByRole("cell")[0]?.textContent;
}

describe("device detail", () => {
  it("shows the device, its charts, interfaces, anomalies and syslog", async () => {
    renderApp("/devices/core-rtr-01");
    expect(await screen.findByRole("heading", { name: "core-rtr-01" })).toBeInTheDocument();
    expect(screen.getByText("1 d 1 h")).toBeInTheDocument(); // uptime

    const traffic = await chart("Tráfico · Te0/0/1");
    expect(
      await within(traffic).findByRole("img", { name: "Gráfica de Tráfico · Te0/0/1" }),
    ).toBeVisible();
    expect(latest(traffic, "Entrada")).toBe("1.2 Gbit/s");
    // The link-down anomaly is on if_oper_up: shaded on link status, not on traffic.
    expect(within(traffic).queryByText(/sombreada/)).toBeNull();
    const link = await chart("Estado del enlace · Te0/0/1");
    expect(within(link).getByText("1 anomalía sombreada")).toBeInTheDocument();

    const loss = await chart("Pérdida de paquetes");
    expect(within(loss).getByText("Sin datos en este periodo.")).toBeInTheDocument();

    expect(screen.getByText("Caída de enlace en Te0/0/1")).toBeInTheDocument();
    expect(screen.getByText("Interface Te0/0/2 changed state to down")).toBeInTheDocument();
    expect(screen.getByText("error")).toBeInTheDocument();
    const interfaces = within(screen.getByRole("region", { name: "Interfaces" }));
    expect(interfaces.getAllByText("10 Gbit/s")).toHaveLength(2);
  });

  it("switches range and interface through the URL", async () => {
    const seen: (string | null)[] = [];
    server.use(
      http.get(`${API}/devices/:name/metrics`, ({ request }) => {
        seen.push(new URL(request.url).searchParams.get("interface"));
        return HttpResponse.json({
          device: "core-rtr-01",
          resolution: "5m",
          start: new Date(Date.now() - 7 * 86_400_000).toISOString(),
          end: new Date().toISOString(),
          series: [],
        });
      }),
    );
    renderApp("/devices/core-rtr-01?range=7d");
    const user = userEvent.setup();
    expect(
      await screen.findByText("Promedios de 5 min · se actualiza cada 5 min"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "7d" })).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByRole("region", { name: "Disponibilidad del enlace · Te0/0/1" }),
    ).toBeVisible();

    await user.selectOptions(screen.getByRole("combobox", { name: "Interfaz" }), "Te0/0/2");
    expect(await screen.findByRole("region", { name: "Tráfico · Te0/0/2" })).toBeInTheDocument();
    expect(seen).toContain("Te0/0/2");

    await user.click(screen.getByRole("button", { name: "1h" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Conectando|En vivo/);
  });

  it("appends live samples from the WebSocket", async () => {
    server.use(
      liveLink.addEventListener("connection", ({ client }) => {
        client.addEventListener("message", (event) => {
          if (typeof event.data !== "string") return;
          const message = JSON.parse(event.data) as { type: string };
          if (message.type === "subscribe") {
            client.send(
              JSON.stringify({
                type: "metrics",
                device: "core-rtr-01",
                t: Date.now(),
                ingested_at_ms: Date.now(),
                samples: [{ metric: "cpu_pct", interface: null, value: 64.5 }],
              }),
            );
          }
        });
      }),
    );
    renderApp("/devices/core-rtr-01?range=1h");
    const cpu = await chart("CPU y memoria");
    await expect.poll(() => latest(cpu, "CPU")).toBe("64.5 %");
    expect(screen.getByRole("status")).toHaveTextContent("En vivo");
  });

  it("reports an unknown device", async () => {
    renderApp("/devices/nope");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      'No se encontró el dispositivo "nope".',
    );
    expect(screen.getByRole("link", { name: "Volver a dispositivos" })).toHaveAttribute(
      "href",
      "/",
    );
  });

  it("reports other failures", async () => {
    server.use(http.get(`${API}/devices/:name`, () => new HttpResponse(null, { status: 500 })));
    renderApp("/devices/core-rtr-01");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No se pudo cargar este dispositivo.",
    );
  });

  it("reports failed metrics, anomalies and syslog", async () => {
    server.use(
      http.get(`${API}/devices/:name/metrics`, () =>
        HttpResponse.json({ detail: "span too long" }, { status: 422 }),
      ),
      http.get(`${API}/anomalies`, () => new HttpResponse(null, { status: 500 })),
      http.get(`${API}/syslog`, () => new HttpResponse(null, { status: 500 })),
    );
    renderApp("/devices/core-rtr-01");
    expect(
      await screen.findByText("No se pudieron cargar las métricas: la solicitud no es válida."),
    ).toBeInTheDocument();
    expect(await screen.findByText("No se pudieron cargar las anomalías.")).toBeInTheDocument();
    expect(await screen.findByText("No se pudo cargar el syslog.")).toBeInTheDocument();
  });
});
