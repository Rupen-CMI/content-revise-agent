/** The Usage page's filters: a period and a person. Every day here is an INDIA day (Asia/Kolkata, UTC+5:30). */
import { shortDay } from "./chart";

export type RangeKey = "all" | "today" | "yesterday" | "month" | "30d" | "custom";

export interface Filter {
  range: RangeKey;
  /** inclusive YYYY-MM-DD India days; null = no limit */
  from: string | null;
  to: string | null;
  /** "" = everyone */
  user: string;
}

export interface DayRange {
  from: string | null;
  to: string | null;
}

const DAY_MS = 86_400_000;
const IST_OFFSET_MS = 330 * 60_000; // India has no daylight saving

export function istDay(d: Date): string {
  return new Date(d.getTime() + IST_OFFSET_MS).toISOString().slice(0, 10);
}

export function addDays(day: string, n: number): string {
  return new Date(Date.parse(`${day}T00:00:00Z`) + n * DAY_MS).toISOString().slice(0, 10);
}

export function inRange(day: string, range: DayRange): boolean {
  return (range.from === null || day >= range.from) && (range.to === null || day <= range.to);
}

export function periodDays(key: Exclude<RangeKey, "custom">, now: Date = new Date()): DayRange {
  const today = istDay(now);
  switch (key) {
    case "today":
      return { from: today, to: today };
    case "yesterday": {
      const day = addDays(today, -1);
      return { from: day, to: day };
    }
    case "month":
      return { from: `${today.slice(0, 7)}-01`, to: today };
    case "30d":
      return { from: addDays(today, -29), to: today };
    default:
      return { from: null, to: null };
  }
}

/** A real calendar date, or null. The round trip rejects 2026-02-31; year 0 is not a date in Postgres. */
function validDay(value: string): string | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return null;
  const ms = Date.parse(`${value}T00:00:00Z`);
  return Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === value ? value : null;
}

export function parseFilter(params: Record<string, string | string[] | undefined>, now: Date = new Date()): Filter {
  const first = (key: string) => {
    const v = params[key];
    return (Array.isArray(v) ? v[0] : v) ?? "";
  };
  const user = first("user").trim().slice(0, 120);
  const all: Filter = { range: "all", from: null, to: null, user };
  const range = first("range");

  if (range === "custom" || (!range && (first("from") || first("to")))) {
    let from = validDay(first("from"));
    let to = validDay(first("to"));
    if (!from && !to) return all;
    if (from && to && from > to) [from, to] = [to, from];
    const today = istDay(now);
    if (from && from > today) return all;
    if (to && to > today) to = today;
    return { range: "custom", from, to, user };
  }
  if (range === "today" || range === "yesterday" || range === "month" || range === "30d") {
    return { range, ...periodDays(range, now), user };
  }
  return all;
}

export function filterHref(f: { range: RangeKey; from?: string | null; to?: string | null; user: string }): string {
  const p = new URLSearchParams();
  if (f.range !== "all") p.set("range", f.range);
  if (f.range === "custom") {
    if (f.from) p.set("from", f.from);
    if (f.to) p.set("to", f.to);
  }
  if (f.user) p.set("user", f.user);
  const query = p.toString();
  return query ? `/?${query}` : "/";
}

export function describeFilter(f: Filter, now: Date = new Date()): string {
  const { from, to } = f;
  switch (f.range) {
    case "today":
      return `Today (${shortDay(from!)})`;
    case "yesterday":
      return `Yesterday (${shortDay(from!)})`;
    case "month":
      return `This month (${shortDay(from!)} to ${shortDay(to!)})`;
    case "30d":
      return `Last 30 days (${shortDay(from!)} to ${shortDay(to!)})`;
    case "custom": {
      const year = istDay(now).slice(0, 4);
      const years = [from, to].filter((d): d is string => d !== null).map((d) => d.slice(0, 4));
      const withYear = years.some((y) => y !== year);
      const text = (day: string) => (withYear ? `${shortDay(day)}, ${day.slice(0, 4)}` : shortDay(day));
      if (from && to) return from === to ? text(from) : `${text(from)} to ${text(to)}`;
      if (from) return `From ${text(from)}`;
      if (to) return `Until ${text(to)}`;
      return "All time";
    }
    default:
      return "All time";
  }
}
