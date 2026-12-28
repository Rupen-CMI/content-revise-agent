import Link from "next/link";
import { CostChart } from "@/components/CostChart";
import { CurrencyNote } from "@/components/CurrencyNote";
import { FilterBar, type PeriodCard } from "@/components/FilterBar";
import { Header } from "@/components/Header";
import { requireAdminPage } from "@/lib/auth";
import { fillRange, scaleCosts } from "@/lib/chart";
import { getMoney } from "@/lib/money";
import { publicError } from "@/lib/errors";
import {
  dashboardStats,
  failedCalls,
  ledger,
  listInstalls,
  outageNow,
  recentRuns,
  runCounts,
  type FailedCallRow,
  type InstallRow,
  type RunRow,
  type Stats,
} from "@/lib/events";
import {
  fmtCost,
  fmtDuration,
  fmtLocation,
  fmtRunStatus,
  fmtTime,
  fmtTokens,
} from "@/lib/format";
import { addDays, describeFilter, istDay, parseFilter, periodDays } from "@/lib/filters";
import { ledgerDays, sumByInstall, sumLedger, type LedgerRow } from "@/lib/ledger";

export const dynamic = "force-dynamic";

const PERIODS: Array<{ key: PeriodCard["key"]; label: string }> = [
  { key: "today", label: "Today" },
  { key: "yesterday", label: "Yesterday" },
  { key: "month", label: "This month" },
  { key: "30d", label: "Last 30 days" },
  { key: "all", label: "All time" },
];

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="stat">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
    </div>
  );
}

export default async function DashboardPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  await requireAdminPage();
  const ctx = await getMoney();
  const { money } = ctx;
  const now = new Date();
  const today = istDay(now);
  let filter = parseFilter(await searchParams, now);
  let installs: InstallRow[] = [];
  let people: string[] = [];
  let stats: Stats | undefined;
  let rows: LedgerRow[] = [];
  let runs: RunRow[] = [];
  let counts = new Map<string, number>();
  let failures: FailedCallRow[] = [];
  let limit = 30;
  let error: string | null = null;
  try {
    // the people come first: an unknown ?user= must not reach the filtered queries
    installs = await listInstalls();
    people = [...new Set(installs.map((i) => i.label).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    if (!people.includes(filter.user)) filter = { ...filter, user: "" };
    if (filter.range !== "all" || filter.user) limit = 100;
    [stats, rows, runs, counts, failures] = await Promise.all([
      dashboardStats(),
      ledger(),
      recentRuns(limit, filter),
      runCounts(filter),
      failedCalls(filter.range === "all" ? { ...filter, from: addDays(today, -6) } : filter),
    ]);
  } catch (e) {
    error = publicError(e);
  }

  const filtered = filter.range !== "all" || filter.user !== "";
  const periods: PeriodCard[] = PERIODS.map(({ key, label }) => {
    const t = sumLedger(rows, periodDays(key, now), filter.user);
    return { key, label, cost: fmtCost(t.cost, money), direct: t.direct > 0 ? fmtCost(t.direct, money) : null };
  });
  const selected = sumLedger(rows, filter, filter.user);
  const byInstall = sumByInstall(rows, filter);
  const shown = filter.user ? installs.filter((i) => i.label === filter.user) : installs;
  const documents = shown.reduce((sum, i) => sum + (counts.get(i.install_id) ?? 0), 0);

  // the daily chart is left out for a single day; an open start begins at the first day with data
  const oneDay = filter.from !== null && filter.from === (filter.to ?? today);
  const chartTo = filter.to ?? today;
  const firstDay = ledgerDays(rows, { from: null, to: null }, filter.user)[0]?.day ?? chartTo;
  let chartFrom = filter.from ?? (filter.range === "all" ? addDays(today, -29) : firstDay);
  if (filter.range === "custom" && chartFrom < firstDay) chartFrom = firstDay;
  const chart = fillRange(ledgerDays(rows, { from: chartFrom, to: chartTo }, filter.user), chartFrom, chartTo);

  return (
    <main className="container">
      <Header active="usage" />

      {error ? (
        <div className="setup-error">
          <strong>Dashboard is not set up yet.</strong>
          <p>{error}</p>
          <p className="muted">
            Set DATABASE_URL (a Neon Postgres connection string) and the other env
            vars in the Vercel project, then redeploy. See monitor/README.md.
          </p>
        </div>
      ) : (
        <>
          {stats && outageNow(stats) ? (
            <div className="setup-error" role="alert">
              AI calls are failing right now: {stats.failed_30m} of {stats.calls_30m} calls in the last 30 minutes
              failed. Check the DeepSeek balance and API key.
            </div>
          ) : null}

          <div className="page-head">
            <h1>Usage</h1>
            <p className="sub">Who is using the agent, what they regenerated, and what it cost.</p>
            <CurrencyNote ctx={ctx} />
          </div>

          <FilterBar filter={filter} people={people} periods={periods} maxDay={today} />

          <section className="section">
            <h2>
              {filter.user || "Everyone"} · {describeFilter(filter, now)}
            </h2>
            <div className="stats selection">
              <Stat label="Cost" value={fmtCost(selected.cost, money)} />
              <Stat label="Documents" value={String(documents)} />
              <Stat label="Tokens" value={fmtTokens(selected.tokens)} />
              <Stat label="Calls" value={String(selected.calls)} />
              <Stat label="Failed calls" value={String(selected.failed)} />
              {selected.direct > 0 ? (
                <Stat label="Direct (not via proxy)" value={fmtCost(selected.direct, money)} />
              ) : null}
              {filter.user ? null : <Stat label="Active users · 7d" value={String(stats?.active_users ?? 0)} />}
            </div>
            <p className="muted">
              Cost and token totals come from the proxy&apos;s own record of every call. Direct spend is self-reported
              by an install that calls DeepSeek itself and is not in the totals. Days are India time.
            </p>
          </section>

          <section className="section">
            <h2>Users</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>User</th>
                    <th>Current name</th>
                    <th>Previous name</th>
                    <th>Last seen</th>
                    <th>Location</th>
                    <th className="num">Runs</th>
                    <th className="num">Cost</th>
                    <th className="num">Tokens</th>
                    <th className="num">Failed</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((row) => {
                    const t = byInstall.get(row.install_id);
                    return (
                      <tr key={row.install_id}>
                        <td>
                          <Link href={`/user/${encodeURIComponent(row.install_id)}`}>
                            {row.label || "(unlabeled)"}
                          </Link>{" "}
                          <span className="mono" title={row.install_id}>
                            {row.install_id.slice(0, 6)}
                          </span>
                        </td>
                        <td>{row.current_name || <span className="muted">not set yet</span>}</td>
                        <td className="dim">{row.previous_name || "—"}</td>
                        <td className="dim">{fmtTime(row.last_seen)}</td>
                        <td className="dim">{row.last_location || "—"}</td>
                        <td className="num">{counts.get(row.install_id) ?? 0}</td>
                        <td className="num">
                          {fmtCost(t?.cost ?? 0, money)}
                          {t && t.direct > 0 ? (
                            <small className="muted"> + {fmtCost(t.direct, money)} direct</small>
                          ) : null}
                        </td>
                        <td className="num dim">{fmtTokens(t?.tokens ?? 0)}</td>
                        <td className="num">{t?.failed || "—"}</td>
                      </tr>
                    );
                  })}
                  {shown.length === 0 && (
                    <tr>
                      <td colSpan={9} className="muted">
                        No events yet. The agent reports here once it is built with MONITOR_URL set.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>

          <section className="section">
            <h2>Recent documents</h2>
            <p className="muted">
              Each document&apos;s cost is matched to the proxy&apos;s record by user and time, so it includes steps the app never reported.
              {" "}A document is listed under the day it was last worked on.
              {runs.length === limit ? ` Showing the latest ${limit}.` : ""}
            </p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Title</th>
                    <th>User</th>
                    <th>Status</th>
                    <th className="num">Cost</th>
                    <th className="num">Time</th>
                    <th>Location</th>
                    <th>When</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={`${r.install_id}:${r.run_key}`}>
                      <td className="wrap">
                        <Link href={`/user/${encodeURIComponent(r.install_id)}`}>
                          {r.title || "(untitled)"}
                        </Link>
                      </td>
                      <td>{r.user_label || "(unlabeled)"}</td>
                      <td>
                        <span className={`badge ${fmtRunStatus(r.status, r.step).cls}`}>
                          {fmtRunStatus(r.status, r.step).text}
                        </span>
                      </td>
                      <td className="num">{fmtCost(r.cost_usd, money)}</td>
                      <td className="num dim">{fmtDuration(r.duration_s)}</td>
                      <td className="dim">{fmtLocation(r.city, r.region, r.country)}</td>
                      <td className="dim">{fmtTime(r.ts)}</td>
                    </tr>
                  ))}
                  {runs.length === 0 && (
                    <tr>
                      <td colSpan={7} className="muted">{filtered ? "No documents in this period." : "Nothing yet."}</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>

          <section className="section">
            <h2>{filter.range === "all" ? "Failed calls · last 7 days" : "Failed calls"}</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>User</th>
                    <th>Day</th>
                    <th className="num">Error code</th>
                    <th className="num">Calls</th>
                    <th>First</th>
                    <th>Last</th>
                  </tr>
                </thead>
                <tbody>
                  {failures.map((f) => (
                    <tr key={`${f.user_label}:${f.day}:${f.http_status}`}>
                      <td>{f.user_label || "(unlabeled)"}</td>
                      <td className="dim">{f.day}</td>
                      <td className="num">{f.http_status}</td>
                      <td className="num">{f.count}</td>
                      <td className="dim">{fmtTime(f.first_ts)}</td>
                      <td className="dim">{fmtTime(f.last_ts)}</td>
                    </tr>
                  ))}
                  {failures.length === 0 && (
                    <tr>
                      <td colSpan={6} className="muted">Nothing yet.</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>

          {oneDay ? null : (
            <section className="section">
              <h2>{filter.range === "all" ? "Daily cost · last 30 days" : "Daily cost"}</h2>
              <CostChart data={scaleCosts(chart, money.rate)} currency={money.currency} />
            </section>
          )}
        </>
      )}
    </main>
  );
}
