import { describe, expect, it } from "vitest";
import { ledgerDays, sumByInstall, sumLedger, type LedgerRow } from "@/lib/ledger";

const row = (install_id: string, person: string, day: string, extra: Partial<LedgerRow> = {}): LedgerRow => ({
  install_id, person, day, cost: 0, tokens: 0, calls: 0, failed: 0, reported: 0, runs: 0, ...extra,
});

const ALL = { from: null, to: null };
const day = (d: string) => ({ from: d, to: d });

const ROWS = [
  row("a", "Priya", "2026-12-01", { cost: 1, reported: 1, tokens: 100, calls: 4, failed: 1, runs: 1 }),
  row("a", "Priya", "2026-12-02", { cost: 2, reported: 2, tokens: 200, calls: 5, runs: 2 }),
  // dev machine: reports more than the proxy saw
  row("b", "Rahul", "2026-12-02", { cost: 0.5, reported: 1.5, runs: 1 }),
];

describe("sumLedger", () => {
  it("sums a range and a person", () => {
    expect(sumLedger(ROWS, ALL, "")).toEqual({ cost: 3.5, tokens: 300, calls: 9, failed: 1, direct: 1 });
    expect(sumLedger(ROWS, day("2026-12-02"), "Priya")).toEqual({ cost: 2, tokens: 200, calls: 5, failed: 0, direct: 0 });
    expect(sumByInstall(ROWS, day("2026-12-02")).get("b")).toMatchObject({ cost: 0.5, direct: 1 });
    expect(sumByInstall(ROWS, day("2026-12-01")).has("b")).toBe(false);
  });

  it("periods add up to the whole", () => {
    const parts = sumLedger(ROWS, day("2026-12-01"), "").cost + sumLedger(ROWS, day("2026-12-02"), "").cost;
    expect(parts).toBeCloseTo(sumLedger(ROWS, ALL, "").cost);
  });

  it("counts direct spend only for an install that is direct over all time", () => {
    const rows = [row("c", "Mei", "2026-12-01", { cost: 0, reported: 0.04 })];
    expect(sumLedger(rows, ALL, "").direct).toBe(0);
  });

  it("does not call a report that crossed midnight direct", () => {
    const rows = [
      row("d", "Mei", "2026-12-01", { cost: 0.4 }),
      row("d", "Mei", "2026-12-02", { reported: 0.4 }),
    ];
    expect(sumLedger(rows, day("2026-12-02"), "").direct).toBe(0);
  });
});

describe("ledgerDays", () => {
  it("sums cost and documents per day, oldest first", () => {
    expect(ledgerDays([...ROWS].reverse(), ALL, "")).toEqual([
      { day: "2026-12-01", cost: 1, runs: 1 },
      { day: "2026-12-02", cost: 2.5, runs: 3 },
    ]);
    expect(ledgerDays(ROWS, ALL, "Rahul")).toEqual([{ day: "2026-12-02", cost: 0.5, runs: 1 }]);
  });
});
