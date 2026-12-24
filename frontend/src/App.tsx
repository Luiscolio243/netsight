import { QueryClientProvider } from "@tanstack/react-query";
import { lazy, Suspense, useState } from "react";
import { BrowserRouter, Route, Routes } from "react-router";
import { AuthProvider } from "./auth/AuthProvider";
import { RequireAuth } from "./auth/RequireAuth";
import { Layout } from "./components/Layout";
import { AlertsPage } from "./pages/AlertsPage";
import { DevicesPage } from "./pages/DevicesPage";
import { LoginPage } from "./pages/LoginPage";
import { makeQueryClient } from "./queryClient";

// The detail page carries ECharts; load it only when a device is opened.
const DeviceDetailPage = lazy(async () => {
  const module = await import("./pages/DeviceDetailPage");
  return { default: module.DeviceDetailPage };
});

const loading = (
  <p className="page-message" role="status">
    Cargando…
  </p>
);

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        element={
          <RequireAuth>
            <Layout />
          </RequireAuth>
        }
      >
        <Route index element={<DevicesPage />} />
        <Route path="alerts" element={<AlertsPage />} />
        <Route
          path="devices/:name"
          element={
            <Suspense fallback={loading}>
              <DeviceDetailPage />
            </Suspense>
          }
        />
        <Route path="*" element={<p className="page-message">Página no encontrada.</p>} />
      </Route>
    </Routes>
  );
}

export function App() {
  const [queryClient] = useState(makeQueryClient);
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
