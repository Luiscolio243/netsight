import { useMemo } from "react";
import { bandsFor, timeSeriesOption } from "../lib/chart";
import { formatValue } from "../lib/format";
import type { Points } from "../lib/series";
import { stats } from "../lib/series";
import type { ChartTheme } from "../lib/theme";
import type { AnomalyOut } from "../api/types";
import { EChart } from "./EChart";
import ui from "./ui.module.css";
import styles from "./MetricChart.module.css";

export interface Line {
  label: string;
  points: Points;
}

interface Props {
  title: string;
  unit: string;
  lines: readonly Line[];
  metrics: readonly string[];
  start: number;
  end: number;
  anomalies: readonly AnomalyOut[];
  theme: ChartTheme;
  iface?: string | null | undefined;
  step?: boolean;
  stale?: boolean;
}

/**
 * One measure per chart (one y-axis). The table under the plot names every series
 * with its latest, minimum and maximum value, so nothing depends on hover or colour.
 */
export function MetricChart(props: Props) {
  const { title, unit, lines, metrics, start, end, anomalies, theme, iface, step, stale } = props;
  const hasData = lines.some((l) => l.points.t.length > 0);
  const bands = useMemo(
    () => bandsFor(anomalies, metrics, end, iface),
    [anomalies, metrics, end, iface],
  );
  const option = useMemo(
    () =>
      timeSeriesOption({
        series: lines.map((l) => ({ name: l.label, t: l.points.t, v: l.points.v })),
        unit,
        start,
        end,
        bands,
        theme,
        step: step ?? false,
      }),
    [lines, unit, start, end, bands, theme, step],
  );

  return (
    <section className={`${ui.card ?? ""} ${stale ? (ui.stale ?? "") : ""}`} aria-label={title}>
      <div className={ui.cardHeader}>
        <h2>{title}</h2>
        {bands.length > 0 && (
          <span className={ui.subtitle}>
            {bands.length} {bands.length === 1 ? "anomaly" : "anomalies"} shaded
          </span>
        )}
      </div>
      {hasData ? (
        <EChart option={option} height={200} label={`${title} chart`} />
      ) : (
        <p className={`${ui.empty ?? ""} ${styles.noData}`}>No data in this period.</p>
      )}
      <table className={styles.stats}>
        <caption className="visually-hidden">{title}: latest, minimum and maximum</caption>
        <thead>
          <tr>
            <th scope="col">Series</th>
            <th scope="col" className="num">
              Latest
            </th>
            <th scope="col" className="num">
              Min
            </th>
            <th scope="col" className="num">
              Max
            </th>
          </tr>
        </thead>
        <tbody>
          {lines.map((line, i) => {
            const s = stats(line.points);
            return (
              <tr key={line.label}>
                <th scope="row">
                  <span
                    className={styles.key}
                    style={{ background: theme.series[i % theme.series.length] }}
                    aria-hidden="true"
                  />
                  {line.label}
                </th>
                <td className="num">{formatValue(s.latest, unit)}</td>
                <td className="num">{formatValue(s.min, unit)}</td>
                <td className="num">{formatValue(s.max, unit)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
