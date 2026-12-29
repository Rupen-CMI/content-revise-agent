import { beforeEach, describe, expect, it, vi } from "vitest";

const db = vi.hoisted(() => ({
  q: vi.fn(),
  getPool: vi.fn(),
  ensureSchema: vi.fn(),
}));
vi.mock("@/lib/db", () => db);
const proxy = vi.hoisted(() => ({ ensureProxySchema: vi.fn() }));
vi.mock("@/lib/proxy-schema", () => proxy);

import { dashboardStats, failedCalls, installSpend, ledger, listInstalls, outageNow, recentRuns, runCounts } from "@/lib/events";

const sql = () => String(db.q.mock.calls[0][0]).replace(/\s+/g, " ");

beforeEach(() => {
  delete process.env.MONITOR_DEMO;
  db.q.mockReset().mockResolvedValue([]);
  db.ensureSchema.mockReset().mockResolvedValue(undefined);
  proxy.ensureProxySchema.mockReset().mockResolvedValue(undefined);
});

describe("money totals come from llm_calls", () => {
  it("ledger: cost from llm_calls, joined to the events per install, person and India day", async () => {
    await ledger();
    expect(sql()).toMatch(/SUM\(cost_usd\) AS cost,.*FROM llm_calls l/);
    expect(sql()).toContain("(l.ts AT TIME ZONE 'Asia/Kolkata')::date AS day");
    expect(sql()).toContain("COALESCE(c.cost, 0)::float8 AS cost");
    expect(sql()).toContain("FULL OUTER JOIN e ON e.install_id = c.install_id AND e.person = c.person AND e.day = c.day");
    expect(proxy.ensureProxySchema).toHaveBeenCalled();
  });

  it("ledger counts distinct documents, keyed per run over all its events", async () => {
    await ledger();
    expect(sql()).toContain("COUNT(DISTINCT r.doc_key)::int AS runs");
    expect(sql()).toContain("JOIN r ON r.install_id = ev.install_id AND r.run_key = COALESCE(NULLIF(run_id, ''), event_id)");
    expect(sql()).toContain("ARRAY_AGG(doc_title ORDER BY ts) FILTER (WHERE doc_title <> '')");
  });

  it("listInstalls names the person by the most-used label", async () => {
    await listInstalls();
    expect(sql()).toContain("mode() WITHIN GROUP (ORDER BY user_label) AS person");
    expect(sql()).not.toContain("llm_calls");
  });

  it("dashboardStats only counts active users and recent calls", async () => {
    await dashboardStats();
    expect(sql()).not.toContain("cost_usd");
    expect(proxy.ensureProxySchema).toHaveBeenCalled();
  });

  it("installSpend: zeros for no rows, installId passed as a parameter", async () => {
    const id = "install-abc-123";
    expect(await installSpend(id)).toEqual({ total_cost: 0, total_tokens: 0, direct_cost: 0, failed_24h: 0 });
    expect(sql()).toMatch(/SUM\(cost_usd\), 0\) AS total_cost.*FROM llm_calls WHERE install_id = \$1/);
    expect(sql()).not.toContain(id);
    expect(db.q.mock.calls[0][1]).toEqual([id]);
    expect(proxy.ensureProxySchema).toHaveBeenCalled();
  });
});

describe("filtered queries", () => {
  const filter = { from: "2026-12-01", to: "2026-12-09", user: "Rupen (dev)" };
  const values = [filter.from, filter.to, filter.user];
  const noValuesInSql = () => values.forEach((v) => expect(sql()).not.toContain(v));

  it("recentRuns filters whole runs with HAVING and parameters, and limits documents", async () => {
    await recentRuns(100, filter);
    expect(sql()).toMatch(/GROUP BY 1, install_id HAVING \(\$1::date IS NULL OR MAX\(ts\) >=/);
    expect(sql()).toContain("WHERE p.person = $3");
    expect(sql()).toContain("MAX(ts) OVER (PARTITION BY install_id, doc_key) AS doc_ts");
    expect(sql()).toContain("DENSE_RANK() OVER (ORDER BY doc_ts DESC, install_id, doc_key)");
    expect(sql()).toContain("WHERE doc_rank <= $4 ORDER BY doc_rank, ts DESC");
    noValuesInSql();
    expect(db.q.mock.calls[0][1]).toEqual([...values, 100]);
  });

  it("recentRuns without a person has no person condition", async () => {
    await recentRuns();
    expect(sql()).not.toContain("p.person =");
    expect(db.q.mock.calls[0][1]).toEqual([null, null, 30]);
  });

  it("failedCalls", async () => {
    await failedCalls(filter);
    expect(sql()).toContain("c.ts < (($2::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')");
    noValuesInSql();
    expect(db.q.mock.calls[0][1]).toEqual([...values, 50]);
  });

  it("runCounts counts distinct documents by each run's last event", async () => {
    db.q.mockResolvedValue([{ install_id: "a", runs: 2 }]);
    expect(await runCounts(filter)).toEqual(new Map([["a", 2]]));
    expect(sql()).toContain("MAX(ts) AS last");
    expect(sql()).toContain("COUNT(DISTINCT COALESCE(NULLIF(btrim(lower(regexp_replace(doc_title, '[[:space:]]+', ' ', 'g'))), ''), run_key))");
    expect(db.q.mock.calls[0][1]).toEqual([filter.from, filter.to]);
  });
});

describe("outageNow", () => {
  it.each([
    [4, 4, false],
    [5, 5, true],
    [5, 10, false],
    [6, 10, true],
    [0, 0, false],
  ])("%i failed of %i calls", (failed_30m, calls_30m, expected) => {
    expect(outageNow({ failed_30m, calls_30m })).toBe(expected);
  });
});
