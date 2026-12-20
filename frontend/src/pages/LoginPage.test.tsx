import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderApp } from "../test/render";
import { API, server } from "../test/server";

vi.mock("../components/EChart", () => ({ EChart: () => null }));

async function signIn(password = "netsight") {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("Username"), " admin ");
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("login", () => {
  beforeEach(() => {
    // No valid refresh cookie: the visitor is anonymous.
    server.use(http.post(`${API}/auth/refresh`, () => new HttpResponse(null, { status: 401 })));
  });

  it("sends anonymous visitors to the login page and back after signing in", async () => {
    let body: unknown = null;
    server.use(
      http.post(`${API}/auth/login`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ access_token: "t", token_type: "bearer", expires_in: 900 });
      }),
    );
    renderApp("/devices/core-rtr-01?range=7d");
    expect(await screen.findByRole("heading", { name: "NetSight" })).toBeInTheDocument();
    await signIn();
    expect(await screen.findByRole("heading", { name: "core-rtr-01" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "7d" })).toHaveAttribute("aria-pressed", "true");
    expect(body).toEqual({ username: "admin", password: "netsight" });
  });

  it("explains a wrong password", async () => {
    server.use(http.post(`${API}/auth/login`, () => new HttpResponse(null, { status: 401 })));
    renderApp("/login");
    await signIn("wrong-password");
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong username or password.");
    expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
  });

  it("explains throttling", async () => {
    server.use(http.post(`${API}/auth/login`, () => new HttpResponse(null, { status: 429 })));
    renderApp("/login");
    await signIn();
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many failed attempts");
  });

  it("reports an unreachable server", async () => {
    server.use(http.post(`${API}/auth/login`, () => HttpResponse.error()));
    renderApp("/login");
    await signIn();
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot reach the server.");
  });
});

describe("session restore", () => {
  it("restores the session from the refresh cookie", async () => {
    renderApp("/login");
    expect(await screen.findByRole("heading", { name: "Devices" })).toBeInTheDocument();
    expect(screen.getByText("admin")).toBeInTheDocument();
  });

  it("signs out", async () => {
    renderApp("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Sign out" }));
    server.use(http.post(`${API}/auth/refresh`, () => new HttpResponse(null, { status: 401 })));
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });

  it("logs out when the session expires", async () => {
    server.use(
      http.get(`${API}/devices`, () => new HttpResponse(null, { status: 401 })),
      http.post(`${API}/auth/refresh`, () => new HttpResponse(null, { status: 401 }), {
        once: false,
      }),
      http.post(
        `${API}/auth/refresh`,
        () => HttpResponse.json({ access_token: "t", token_type: "bearer", expires_in: 900 }),
        { once: true },
      ),
    );
    renderApp("/");
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });
});
