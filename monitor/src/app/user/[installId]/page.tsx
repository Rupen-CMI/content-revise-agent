import Link from "next/link";
import { CurrencyNote } from "@/components/CurrencyNote";
import { Header } from "@/components/Header";
import { requireAdminPage } from "@/lib/auth";
import { publicError } from "@/lib/errors";
import { getMoney } from "@/lib/money";
import {
  installSpend,
  userLabel,
  userLocations,
  userNames,
  userRuns,
  type InstallNames,
  type InstallSpend,
  type LocationRow,
} from "@/lib/events";
import type { DocumentRow } from "@/lib/documents";
import { fmtCost, fmtDuration, fmtLocation, fmtRunStatus, fmtTime, fmtTokens } from "@/lib/format";

export const dynamic = "force-dynamic";

export default async function UserPage({
  params,
}: {
  params: Promise<{ installId: string }>;
}) {
  await requireAdminPage();
  const { installId } = await params;
  const ctx = await getMoney();
  const { money } = ctx;

  let runs: DocumentRow[] = [];
  let locations: LocationRow[] = [];
  let label = "";
  let names: InstallNames = { current: "", previous: "" };
  let spend: InstallSpend = { total_cost: 0, total_tokens: 0, direct_cost: 0, failed_24h: 0 };
  let error: string | null = null;
  try {
    [runs, locations, label, names, spend] = await Promise.all([
      userRuns(installId),
      userLocations(installId),
      userLabel(installId),
      userNames(installId),
      installSpend(installId),
    ]);
  } catch (e) {
    error = publicError(e);
  }

  return (
    <main className="container">
      <Header active="usage" />

      {error ? (
        <div className="setup-error">
          <strong>Could not load this user.</strong>
          <p>{error}</p>
        </div>
      ) : (
        <>
          <div className="page-head">
            <Link href="/" className="back">← All users</Link>
            <h1>
              {names.current || label || "(unlabeled)"}{" "}
              <span className="mono">{installId.slice(0, 8)}</span>
            </h1>
            <p className="sub">
              {names.previous ? <>Previously “{names.previous}” · </> : null}
              {label && names.current && label !== names.current ? <>Issued to {label} · </> : null}
              {runs.length === 100 ? "latest 100 documents" : `${runs.length} document${runs.length === 1 ? "" : "s"}`} ·{" "}
              {fmtCost(spend.total_cost, money)} total ·{" "}
              {fmtTokens(spend.total_tokens)} tokens
              {spend.direct_cost > 0 ? <> · {fmtCost(spend.direct_cost, money)} direct</> : null}
              {spend.failed_24h > 0 ? (
                <> · {spend.failed_24h} failed call{spend.failed_24h === 1 ? "" : "s"} in 24h</>
              ) : null}
            </p>
            <CurrencyNote ctx={ctx} />
          </div>

          <section className="section">
            <h2>Documents</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Title</th>
                    <th>Status</th>
                    <th className="num">Attempts</th>
                    <th className="num">Words</th>
                    <th className="num">Cost</th>
                    <th className="num">Time</th>
                    <th>Location</th>
                    <th>When</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={r.doc_key}>
                      <td className="wrap">
                        {r.doc_title || r.title || "(untitled)"}
                        {r.title && r.title !== r.doc_title ? <small className="sub-line">→ {r.title}</small> : null}
                      </td>
                      <td>
                        <span className={`badge ${fmtRunStatus(r.status, r.step).cls}`}>
                          {fmtRunStatus(r.status, r.step).text}
                        </span>
                      </td>
                      <td className="num">{r.attempts}</td>
                      <td className="num dim">{r.word_count ?? "—"}</td>
                      <td className="num">{fmtCost(r.cost_usd, money)}</td>
                      <td className="num dim">{fmtDuration(r.duration_s)}</td>
                      <td className="dim">{fmtLocation(r.city, r.region, r.country)}</td>
                      <td className="dim">{fmtTime(r.ts)}</td>
                    </tr>
                  ))}
                  {runs.length === 0 && (
                    <tr>
                      <td colSpan={8} className="muted">No documents for this install yet.</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>

          <section className="section">
            <h2>Locations</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Location</th>
                    <th className="num">Events</th>
                    <th>Last seen</th>
                  </tr>
                </thead>
                <tbody>
                  {locations.map((l) => (
                    <tr key={`${l.city}-${l.region}-${l.country}`}>
                      <td>{fmtLocation(l.city, l.region, l.country)}</td>
                      <td className="num">{l.visits}</td>
                      <td className="dim">{fmtTime(l.last_seen)}</td>
                    </tr>
                  ))}
                  {locations.length === 0 && (
                    <tr>
                      <td colSpan={3} className="muted">
                        No location data. Events only get a city when they arrive through Vercel.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </main>
  );
}
