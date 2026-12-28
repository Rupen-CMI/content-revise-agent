import { SYMBOL, type Currency } from "./currency";
import type { DailyCost } from "./events";

export interface ChartPoint {
  day: string; // YYYY-MM-DD (India day)
  cost: number;
  runs: number;
}

const DAY_MS = 86_400_000;

/** One point per day from `from` to `to`, inclusive: days without spend become zeros so the x-axis is
 * continuous instead of squeezing the active days together. */
export function fillRange(data: DailyCost[], from: string, to: string): ChartPoint[] {
  const byDay = new Map(data.map((d) => [d.day, d]));
  const end = Date.parse(`${to}T00:00:00Z`);
  const out: ChartPoint[] = [];
  for (let t = Date.parse(`${from}T00:00:00Z`); t <= end; t += DAY_MS) {
    const day = new Date(t).toISOString().slice(0, 10);
    const hit = byDay.get(day);
    out.push({ day, cost: Number(hit?.cost ?? 0), runs: Number(hit?.runs ?? 0) });
  }
  return out;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "2026-10-03" -> "Oct 3" (no locale dependence, so server and client render the same text). */
export function shortDay(day: string): string {
  const [, m, d] = day.split("-");
  return `${MONTHS[Number(m) - 1] ?? m} ${Number(d)}`;
}

/** The same points with their cost multiplied by `rate`, to plot in another currency. */
export function scaleCosts(points: ChartPoint[], rate: number): ChartPoint[] {
  return rate === 1 ? points : points.map((p) => ({ ...p, cost: p.cost * rate }));
}

/** Compact y-axis label for a value already in `currency`: $0.05, $1.2, $12 or ₹0.05, ₹1.2, ₹12. */
export function axisCost(v: number, currency: Currency = "USD"): string {
  const s = SYMBOL[currency];
  if (v === 0) return `${s}0`;
  if (v < 1) return `${s}${v.toFixed(2)}`;
  if (v < 10) return `${s}${v.toFixed(1)}`;
  return `${s}${Math.round(v)}`;
}
