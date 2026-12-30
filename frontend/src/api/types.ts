import type { components } from "./schema";

type Schemas = components["schemas"];

export type DeviceSummary = Schemas["DeviceSummary"];
export type DeviceDetail = Schemas["DeviceDetail"];
export type InterfaceOut = Schemas["InterfaceOut"];
export type MetricsResponse = Schemas["MetricsResponse"];
export type SeriesOut = Schemas["SeriesOut"];
export type AnomalyOut = Schemas["AnomalyOut"];
export type SyslogOut = Schemas["SyslogOut"];
export type AlertOut = Schemas["AlertOut"];
export type DeliveryOut = Schemas["DeliveryOut"];
export type UserOut = Schemas["UserOut"];
export type TokenResponse = Schemas["TokenResponse"];
export type DeviceStatus = DeviceSummary["status"];
export type Severity = AnomalyOut["severity"];
export type AlertStatus = AlertOut["status"];
export type Channel = DeliveryOut["channel"];
