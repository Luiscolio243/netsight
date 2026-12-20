import { LineChart } from "echarts/charts";
import {
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  TooltipComponent,
} from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { useEffect, useRef } from "react";

// Only the modules the dashboard uses, to keep the bundle small.
echarts.use([
  LineChart,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  TooltipComponent,
  CanvasRenderer,
]);

type LocaleOption = Exclude<NonNullable<echarts.EChartsInitOpts["locale"]>, string>;

/**
 * Month and day names for the time axis. ECharts fills every other key from its
 * English default, so only the time names are needed (no extra locale bundle).
 */
const SPANISH: Pick<LocaleOption, "time"> = {
  time: {
    month: [
      "enero",
      "febrero",
      "marzo",
      "abril",
      "mayo",
      "junio",
      "julio",
      "agosto",
      "septiembre",
      "octubre",
      "noviembre",
      "diciembre",
    ],
    monthAbbr: ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"],
    dayOfWeek: ["domingo", "lunes", "martes", "miércoles", "jueves", "viernes", "sábado"],
    dayOfWeekAbbr: ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"],
  },
};

interface Props {
  option: echarts.EChartsCoreOption;
  height: number;
  label: string;
}

/** Thin wrapper: owns the ECharts instance, resizes with its container. */
export function EChart({ option, height, label }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const element = container.current;
    if (element === null) return;
    const instance = echarts.init(element, undefined, {
      renderer: "canvas",
      locale: SPANISH as LocaleOption,
    });
    chart.current = instance;
    const observer = new ResizeObserver(() => {
      instance.resize();
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
      instance.dispose();
      chart.current = null;
    };
  }, []);

  useEffect(() => {
    chart.current?.setOption(option, { notMerge: true, lazyUpdate: true });
  }, [option]);

  return <div ref={container} style={{ height }} role="img" aria-label={label} />;
}
