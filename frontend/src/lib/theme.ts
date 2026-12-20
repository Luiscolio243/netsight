import { useSyncExternalStore } from "react";

/**
 * Chart colours. Categorical slots are the validated default palette of the dataviz
 * guide, assigned in fixed order (never cycled); status colours are reserved for state
 * and always shipped with an icon and a label.
 */
export interface ChartTheme {
  surface: string;
  textPrimary: string;
  textSecondary: string;
  grid: string;
  axis: string;
  series: readonly string[];
  status: { good: string; warning: string; serious: string; critical: string; neutral: string };
}

export const LIGHT: ChartTheme = {
  surface: "#ffffff",
  textPrimary: "#191919",
  textSecondary: "#666666",
  grid: "#e7e7e7",
  axis: "#c2c2c2",
  series: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
  status: {
    good: "#0aac23",
    warning: "#fbb315",
    serious: "#f18a59",
    critical: "#dc3c3d",
    neutral: "#8a8a8a",
  },
};

export const DARK: ChartTheme = {
  surface: "#191919",
  textPrimary: "#efefef",
  textSecondary: "#9c9c9c",
  grid: "#303030",
  axis: "#474747",
  series: ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
  status: {
    good: "#0aac23",
    warning: "#fbb315",
    serious: "#f18a59",
    critical: "#dc3c3d",
    neutral: "#7a7a7a",
  },
};

const QUERY = "(prefers-color-scheme: dark)";

function subscribe(onChange: () => void): () => void {
  const media = window.matchMedia(QUERY);
  media.addEventListener("change", onChange);
  return () => {
    media.removeEventListener("change", onChange);
  };
}

/** The chart theme for the OS colour scheme, updated when it changes. */
export function useChartTheme(): ChartTheme {
  const dark = useSyncExternalStore(
    subscribe,
    () => window.matchMedia(QUERY).matches,
    () => false,
  );
  return dark ? DARK : LIGHT;
}
