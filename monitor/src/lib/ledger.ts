/** Adds up the ledger (one row per install, person and India day) for a period and a person. */
import type { DailyCost } from "./events";
import { inRange, type DayRange } from "./filters";

export interface LedgerRow {
  install_id: string;
  person: string;
  day: string;
  /** cost, tokens, calls and failed come from the proxy's record of every call */
  cost: number;
  tokens: number;
  calls: number;
  failed: number;
  /** the cost the app itself reported */
  reported: number;
  /** documents active that day */
  runs: number;
}

export interface Totals {
  cost: number;
  tokens: number;
  calls: number;
  failed: number;
  /** reported spend that did not go through the proxy; not part of cost */
  direct: number;
}

/** Smaller differences between reported and proxied cost are client clock/price drift, not real calls. */
const DIRECT_MIN_USD = 0.05;

/**
 * Whether an install spends directly is decided on its ALL-TIME difference, so a call and its report landing
 * on two sides of midnight do not look like direct spend. Always pass the full ledger.
 */
function totalsByInstall(rows: LedgerRow[], range: DayRange, user: string): Map<string, Totals> {
  const allTime = new Map<string, number>();
  for (const r of rows) allTime.set(r.install_id, (allTime.get(r.install_id) ?? 0) + Number(r.reported) - Number(r.cost));

  const sums = new Map<string, Totals & { reported: number }>();
  for (const r of rows) {
    if (!inRange(r.day, range) || (user && r.person !== user)) continue;
    const t = sums.get(r.install_id) ?? { cost: 0, tokens: 0, calls: 0, failed: 0, direct: 0, reported: 0 };
    t.cost += Number(r.cost);
    t.tokens += Number(r.tokens);
    t.calls += Number(r.calls);
    t.failed += Number(r.failed);
    t.reported += Number(r.reported);
    sums.set(r.install_id, t);
  }

  return new Map(
    [...sums].map(([id, { reported, ...t }]) => [
      id,
      { ...t, direct: allTime.get(id)! > DIRECT_MIN_USD ? Math.max(0, reported - t.cost) : 0 },
    ]),
  );
}

export function sumByInstall(rows: LedgerRow[], range: DayRange): Map<string, Totals> {
  return totalsByInstall(rows, range, "");
}

export function sumLedger(rows: LedgerRow[], range: DayRange, user: string): Totals {
  const out: Totals = { cost: 0, tokens: 0, calls: 0, failed: 0, direct: 0 };
  for (const t of totalsByInstall(rows, range, user).values()) {
    out.cost += t.cost;
    out.tokens += t.tokens;
    out.calls += t.calls;
    out.failed += t.failed;
    out.direct += t.direct;
  }
  return out;
}

export function ledgerDays(rows: LedgerRow[], range: DayRange, user: string): DailyCost[] {
  const byDay = new Map<string, DailyCost>();
  for (const r of rows) {
    if (!inRange(r.day, range) || (user && r.person !== user)) continue;
    const d = byDay.get(r.day) ?? { day: r.day, cost: 0, runs: 0 };
    d.cost += Number(r.cost);
    d.runs += Number(r.runs);
    byDay.set(r.day, d);
  }
  return [...byDay.values()].sort((a, b) => a.day.localeCompare(b.day));
}
