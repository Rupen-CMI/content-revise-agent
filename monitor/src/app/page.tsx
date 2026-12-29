import Link from "next/link";
import type { ReactNode } from "react";
import { CostChart } from "@/components/CostChart";
import { CurrencyNote } from "@/components/CurrencyNote";
import { FilterBar } from "@/components/FilterBar";
import { Header } from "@/components/Header";
import { requireAdminPage } from "@/lib/auth";
import { fillRange, scaleCosts, shortDay } from "@/lib/chart";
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
import type { DocumentRow } from "@/lib/documents";
import {
  fmtCost,
  fmtCostShort,
  fmtCount,
  fmtDuration,
  fmtHttpError,
  fmtRunStatus,
  fmtTime,
  fmtTokens,
  fmtWhen,
} from "@/lib/format";
import { addDays, describeFilter, filterHref, istDay, parseFilter, periodDays, type RangeKey } from "@/lib/filters";
import { ledgerDays, sumByInstall, sumLedger, type LedgerRow } from "@/lib/ledger";

export const dynamic = "force-dynamic";

const PERIODS: Array<{ key: Exclude<RangeKey, "custom">; label: string }> = [
  { key: "today", label: "Today" },
  { key: "yesterday", label: "Yesterday" },
  { key: "month", label: "This month" },
  { key: "30d", label: "Last 30 days" },
  { key: "all", label: "All time" },
];

function Card({ title, sub, children }: { title: string; sub?: string; children: ReactNode }) {
  return (
    <section className="card">
      <header>
        <h2>{title}</h2>
        {sub ? <span className="card-sub">{sub}</span> : null}
      </header>
      {children}
    </section>
  );
}

function Kpi({
  label,
  value,
  note,
  primary,
  danger,
}: {
  label: string;
  value: string;
  note: string;
  primary?: boolean;
  danger?: boolean;
}) {
  return (
    <div className={primary ? "kpi primary" : "kpi"}>
      <div className="label">{label}</div>
      <div className={danger ? "value danger" : "value"}>{value}</div>
      <small>{note}</small>
    </div>
  );
}

/** The shared status text, in plainer words for finished documents. */
function statusText(status: RunRow["status"], step: RunRow["step"]): string {
  const { text } = fmtRunStatus(status, step);
  return text === "ok" ? "finished" : text === "error" ? "failed" : text;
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
  let runs: DocumentRow[] = [];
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
  const periods = PERIODS.map((p) => ({ ...p, ...sumLedger(rows, periodDays(p.key, now), filter.user) }));
  const selected = sumLedger(rows, filter, filter.user);
  const byInstall = sumByInstall(rows, filter);
  const shown = filter.user ? installs.filter((i) => i.label === filter.user) : installs;
  const documents = shown.reduce((sum, i) => sum + (counts.get(i.install_id) ?? 0), 0);
  const failedShare = selected.calls > 0 ? (selected.failed / selected.calls) * 100 : 0;

  // installs that never had a document or a call are noise, unless there is nothing else to show
  const used = new Set(rows.filter((r) => Number(r.runs) > 0 || Number(r.calls) > 0).map((r) => r.install_id));
  const active = shown.filter((i) => used.has(i.install_id));
  const users = [...(active.length ? active : shown)].sort(
    (a, b) =>
      (byInstall.get(b.install_id)?.cost ?? 0) - (byInstall.get(a.install_id)?.cost ?? 0) ||
      new Date(b.last_seen).getTime() - new Date(a.last_seen).getTime(),
  );
  const topCost = Math.max(0, ...users.map((i) => byInstall.get(i.install_id)?.cost ?? 0));

  // a single day is shown with the 30 days that lead up to it; an open start begins at the first day with data
  const oneDay = filter.from !== null && filter.from === (filter.to ?? today);
  const chartTo = filter.to ?? today;
  const firstDay = ledgerDays(rows, { from: null, to: null }, filter.user)[0]?.day ?? chartTo;
  let chartFrom = filter.from ?? (filter.range === "all" ? addDays(today, -29) : firstDay);
  if (filter.range === "custom" && chartFrom < firstDay) chartFrom = firstDay;
  if (oneDay) chartFrom = addDays(chartTo, -29);
  const chart = fillRange(ledgerDays(rows, { from: chartFrom, to: chartTo }, filter.user), chartFrom, chartTo);
  const chartSub = oneDay
    ? `30 days to ${shortDay(chartTo)}`
    : filter.range === "all"
      ? "last 30 days"
      : describeFilter(filter, now);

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
            <div className="setup-error banner" role="alert">
              AI calls are failing right now: {stats.failed_30m} of {stats.calls_30m} calls in the last 30 minutes
              failed. Check the DeepSeek balance and API key.
            </div>
          ) : null}

          <div className="head-row">
            <div className="page-head">
              <h1>Usage</h1>
              <p className="sub">
                {filter.user || "Everyone"} · {describeFilter(filter, now)}
              </p>
            </div>
            <FilterBar filter={filter} people={people} maxDay={today} />
          </div>
          <CurrencyNote ctx={ctx} />

          <div className="kpis">
            <Kpi
              primary
              label="Cost"
              value={fmtCostShort(selected.cost, money)}
              note={selected.direct > 0 ? `+ ${fmtCostShort(selected.direct, money)} direct` : "through the proxy"}
            />
            <Kpi label="Documents" value={fmtCount(documents)} note="worked on in this period" />
            <Kpi label="AI calls" value={fmtCount(selected.calls)} note="sent to DeepSeek" />
            <Kpi
              label="Failed calls"
              value={fmtCount(selected.failed)}
              note={`${failedShare.toFixed(1)}% of calls`}
              danger={selected.failed > 0}
            />
            <Kpi label="Tokens" value={fmtTokens(selected.tokens)} note="input and output" />
            {filter.user ? null : (
              <Kpi label="Active users" value={fmtCount(stats?.active_users)} note="last 7 days" />
            )}
          </div>

          <div className="split">
            <Card title="Daily cost" sub={chartSub}>
              <div className="card-body">
                <CostChart data={scaleCosts(chart, money.rate)} currency={money.currency} />
              </div>
            </Card>
            <Card title="Cost by period">
              <ul className="periods">
                {periods.map((p) => (
                  <li key={p.key}>
                    <Link
                      href={filterHref({ range: p.key, user: filter.user })}
                      aria-current={filter.range === p.key ? "true" : undefined}
                    >
                      <span>{p.label}</span>
                      <span className="amount">
                        {fmtCostShort(p.cost, money)}
                        {p.direct > 0 ? (
                          <small className="sub-line">+ {fmtCostShort(p.direct, money)} direct</small>
                        ) : null}
                      </span>
                    </Link>
                  </li>
                ))}
              </ul>
            </Card>
          </div>

          <Card title="Users">
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>User</th>
                    <th>Last seen</th>
                    <th>Location</th>
                    <th className="num">Documents</th>
                    <th className="num">Cost</th>
                    <th className="num">Tokens</th>
                    <th className="num">Failed</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((row) => {
                    const t = byInstall.get(row.install_id);
                    const cost = t?.cost ?? 0;
                    const name = row.current_name || row.label || "(unlabeled)";
                    return (
                      <tr key={row.install_id}>
                        <td>
                          <Link className="user-name" href={`/user/${encodeURIComponent(row.install_id)}`}>
                            {name}
                          </Link>
                          <small className="sub-line">
                            {row.label && row.label !== name ? `${row.label} · ` : null}
                            <span className="mono" title={row.install_id}>
                              {row.install_id.slice(0, 6)}
                            </span>
                            {row.previous_name ? ` · previously ${row.previous_name}` : null}
                          </small>
                        </td>
                        <td className="dim" title={fmtTime(row.last_seen)}>{fmtWhen(row.last_seen, now)}</td>
                        <td className="dim">{row.last_location || "—"}</td>
                        <td className="num">{fmtCount(counts.get(row.install_id))}</td>
                        <td className="num cost-cell">
                          <span title={fmtCost(cost, money)}>{fmtCostShort(cost, money)}</span>
                          {t && t.direct > 0 ? (
                            <small className="sub-line">+ {fmtCostShort(t.direct, money)} direct</small>
                          ) : null}
                          <span className="share" aria-hidden="true">
                            <span style={{ width: `${topCost > 0 ? (cost / topCost) * 100 : 0}%` }} />
                          </span>
                        </td>
                        <td className="num dim">{fmtTokens(t?.tokens ?? 0)}</td>
                        <td className="num">{t?.failed ? fmtCount(t.failed) : "—"}</td>
                      </tr>
                    );
                  })}
                  {users.length === 0 && (
                    <tr>
                      <td colSpan={7} className="muted">
                        No events yet. The agent reports here once it is built with MONITOR_URL set.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </Card>

          <Card title="Documents" sub={runs.length === limit ? `latest ${limit}` : undefined}>
            <div className="table-scroll tall">
              <table>
                <thead>
                  <tr>
                    <th>Title</th>
                    <th>User</th>
                    <th>Status</th>
                    <th className="num">Attempts</th>
                    <th className="num">Cost</th>
                    <th className="num">Time taken</th>
                    <th>Last worked on</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={`${r.install_id}:${r.doc_key}`}>
                      <td className="wrap">
                        <Link
                          className="clamp"
                          title={r.doc_title || r.title || "(untitled)"}
                          href={`/user/${encodeURIComponent(r.install_id)}`}
                        >
                          {r.doc_title || r.title || "(untitled)"}
                        </Link>
                        {r.title && r.title !== r.doc_title ? <small className="sub-line">→ {r.title}</small> : null}
                      </td>
                      <td>{r.user_label || "(unlabeled)"}</td>
                      <td>
                        <span className={`badge ${fmtRunStatus(r.status, r.step).cls}`}>
                          {statusText(r.status, r.step)}
                        </span>
                      </td>
                      <td className="num">{fmtCount(r.attempts)}</td>
                      <td className="num">{fmtCost(r.cost_usd, money)}</td>
                      <td className="num dim">{fmtDuration(r.duration_s)}</td>
                      <td className="dim" title={fmtTime(r.ts)}>{fmtWhen(r.ts, now)}</td>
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
          </Card>

          <Card title="Failed calls" sub={filter.range === "all" ? "last 7 days" : undefined}>
            {failures.length === 0 ? (
              <p className="muted card-empty">No failed calls in this period.</p>
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>User</th>
                      <th>Day</th>
                      <th>What happened</th>
                      <th className="num">Calls</th>
                      <th>First</th>
                      <th>Last</th>
                    </tr>
                  </thead>
                  <tbody>
                    {failures.map((f) => (
                      <tr key={`${f.user_label}:${f.day}:${f.http_status}`}>
                        <td>{f.user_label || "(unlabeled)"}</td>
                        <td className="dim">{shortDay(f.day)}</td>
                        <td>
                          {fmtHttpError(f.http_status)} <span className="mono">{f.http_status}</span>
                        </td>
                        <td className="num">{fmtCount(f.count)}</td>
                        <td className="dim" title={fmtTime(f.first_ts)}>{fmtWhen(f.first_ts, now)}</td>
                        <td className="dim" title={fmtTime(f.last_ts)}>{fmtWhen(f.last_ts, now)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <details className="about">
            <summary>How these numbers are worked out</summary>
            <ul>
              <li>Cost and token totals come from the proxy&apos;s own record of every call.</li>
              <li>
                Direct spend is self-reported by a computer that calls DeepSeek itself. It is not in the totals.
              </li>
              <li>
                A document&apos;s cost is matched to the proxy&apos;s record by user and time, so it includes steps the
                app never reported.
              </li>
              <li>
                A document is one original article per user. Starting it again counts as another attempt, not another
                document.
              </li>
              <li>
                A document worked on in two days counts on both days, with each day&apos;s own attempts and cost; longer
                periods count it once.
              </li>
              <li>Days are India time.</li>
            </ul>
          </details>
        </>
      )}
    </main>
  );
}
