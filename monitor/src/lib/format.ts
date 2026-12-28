import { shortDay } from "./chart";
import { fmtMoney, SYMBOL, toDisplay, USD_MONEY, type Money } from "./currency";

/** A cost STORED in USD, shown in the visitor's currency (USD when `money` is omitted). */
export function fmtCost(usd: number | string | null | undefined, money: Money = USD_MONEY): string {
  return fmtMoney(toDisplay(usd, money), money.currency);
}

/** A headline cost: two decimals from a cent up, the full precision of fmtCost below that. */
export function fmtCostShort(usd: number | string | null | undefined, money: Money = USD_MONEY): string {
  const v = toDisplay(usd, money);
  if (!v) return `${SYMBOL[money.currency]}0.00`;
  if (v < 0.01) return fmtCost(usd, money);
  return `${SYMBOL[money.currency]}${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtCount(n: number | null | undefined): string {
  return n != null && Number.isFinite(n) ? Math.round(n).toLocaleString("en-US") : "0";
}

/** What a failed call's HTTP status means to the reader. */
export function fmtHttpError(status: number): string {
  if (status === 502) return "AI service unavailable";
  if (status === 504) return "Timed out";
  if (status === 429) return "Too many requests";
  if (status === 400) return "Request rejected";
  return "Error";
}

export function fmtTokens(n: number | string | null | undefined): string {
  const v = typeof n === "string" ? Number(n) : n ?? 0;
  if (!Number.isFinite(v)) return "—";
  if (v >= 1e9) return `${(v / 1e9).toFixed(1)}B`;
  if (v >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
  if (v >= 1e3) return `${(v / 1e3).toFixed(1)}k`;
  return String(v);
}

export function fmtDuration(s: number | null | undefined): string {
  if (s == null || !Number.isFinite(s)) return "—";
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
  return `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`;
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  // Shown in India Standard Time (UTC+5:30, no daylight saving): the people using the agent are in India.
  return `${new Date(d.getTime() + IST_OFFSET_MS).toISOString().slice(0, 16).replace("T", " ")} IST`;
}

const IST_OFFSET_MS = 330 * 60 * 1000;

/** India time for tables, like "Dec 28, 15:48"; the year is added when it is not the current India year. */
export function fmtWhen(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const local = new Date(d.getTime() + IST_OFFSET_MS).toISOString();
  const year = local.slice(0, 4);
  const thisYear = new Date(now.getTime() + IST_OFFSET_MS).toISOString().slice(0, 4);
  return `${shortDay(local.slice(0, 10))}${year === thisYear ? "" : `, ${year}`}, ${local.slice(11, 16)}`;
}

/** "step2" -> "Step 2", "finalize" -> "Finalize"; anything unknown is shown as sent. */
export function fmtStep(step: string | null | undefined): string {
  const s = (step ?? "").trim();
  const m = /^step(\d)$/.exec(s);
  if (m) return `Step ${m[1]}`;
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
}

/** Badge class + text for a run. A run that never finalized says how far it got, e.g. "unfinished · Step 2". */
export function fmtRunStatus(status: string | null | undefined, step: string | null | undefined): { cls: string; text: string } {
  if (status === "error") return { cls: "error", text: "error" };
  if (status === "running" || status === "unfinished") {
    const at = fmtStep(step);
    return { cls: status, text: at ? `${status} · ${at}` : status };
  }
  return { cls: "ok", text: status ?? "ok" };
}

export function fmtLocation(city: string, region: string, country: string): string {
  const parts = [city, country].filter((p) => p && p.trim() !== "");
  return parts.length ? parts.join(", ") : "—";
}
