import { describe, expect, it } from "vitest";
import {
  kindLabel,
  metricLabel,
  resolutionLabel,
  SEVERITY_LABEL,
  sourceLabel,
  STATUS_LABEL,
  syslogSeverity,
} from "./labels";

describe("labels", () => {
  it("translates API codes", () => {
    expect(STATUS_LABEL.down).toBe("Caído");
    expect(SEVERITY_LABEL.critical).toBe("Crítica");
    expect(kindLabel("link_down")).toBe("Caída de enlace");
    expect(kindLabel("above_normal")).toBe("Por encima de lo normal");
    expect(kindLabel("link_state")).toBe("Estado del enlace anómalo");
    expect(metricLabel("probe_loss_pct")).toBe("pérdida de paquetes");
    expect(sourceLabel("ground_truth")).toBe("falla simulada");
    expect(resolutionLabel("5m")).toBe("Promedios de 5 min");
  });

  it("shows unknown codes as they come", () => {
    expect(kindLabel("new_kind")).toBe("new_kind");
    expect(metricLabel("new_metric")).toBe("new_metric");
    expect(sourceLabel("other")).toBe("other");
  });

  it("names syslog severities", () => {
    expect(syslogSeverity(0)).toBe("emergencia");
    expect(syslogSeverity(3)).toBe("error");
    expect(syslogSeverity(7)).toBe("depuración");
    expect(syslogSeverity(null)).toBe("desconocida");
    expect(syslogSeverity(9)).toBe("desconocida");
  });
});
