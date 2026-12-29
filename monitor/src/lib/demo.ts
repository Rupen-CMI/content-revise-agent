// DEMO DATA for looking at the dashboard without a database (`npm run demo`).
// Hard-disabled in production builds: it needs MONITOR_DEMO=1 AND NODE_ENV !== "production",
// and `next build`/Vercel always run with NODE_ENV=production, so this can never serve fake data live.
import { foldDocuments, type DocumentRow } from "./documents";
import type { FailedCallRow, InstallRow, InstallSpend, LocationRow, RunRow, Selection, Stats } from "./events";
import { inRange, istDay, type DayRange } from "./filters";
import type { LedgerRow } from "./ledger";
import type { TokenListRow } from "./tokens";

export function demoEnabled(): boolean {
  return process.env.MONITOR_DEMO === "1" && process.env.NODE_ENV !== "production";
}

const USERS = [
  { id: "9f1c2a7e-4b1d-4c55-8a10-aaaa00000001", label: "Priya Nair", name: "Priya Nair", prev: "", city: "Mumbai", region: "MH", country: "IN", runs: 14 },
  { id: "3be8d4f0-77a2-49b6-9d3e-aaaa00000002", label: "Rahul Verma", name: "Rahul Verma", prev: "Rahul V", city: "Bengaluru", region: "KA", country: "IN", runs: 9 },
  { id: "c04a6e91-2f38-4d7c-b5a1-aaaa00000003", label: "Aisha Khan", name: "Aisha", prev: "", city: "Dubai", region: "DU", country: "AE", runs: 6 },
  { id: "5d7f3b12-90cc-4e84-a6f7-aaaa00000004", label: "Daniel Brooks", name: "Daniel Brooks", prev: "Dan B.", city: "London", region: "ENG", country: "GB", runs: 4 },
  { id: "e2a9c8d5-1f46-4a0b-8c3d-aaaa00000005", label: "Mei Tan", name: "Mei Tan", prev: "", city: "Singapore", region: "SG", country: "SG", runs: 2 },
];

const TITLES = [
  "Global Wealth Management Market: Digital Advisory Reshapes Client Onboarding",
  "Web Scraping Software Market Outlook: Anti-Bot Defenses Drive Proxy Demand",
  "Marketing Automation Platforms: Why Mid-Market Buyers Are Consolidating Stacks",
  "Family Office Services Market Surges as Intergenerational Wealth Transfers Accelerate",
  "Data Extraction Tools Market: AI Parsers Replace Rule-Based Scrapers",
  "Customer Data Platform Market Trends: Privacy Rules Reshape Identity Resolution",
  "Robo-Advisory Market: Hybrid Models Win the Affluent Segment",
  "Email Marketing Software Market: Deliverability Becomes the Differentiator",
  "Private Banking Technology Market: Core Modernisation Gathers Pace",
  "Social Media Analytics Market: Brands Shift Budgets to Creator Measurement",
];

// small deterministic PRNG so the demo looks the same on every start
function rng(seed: number) {
  let s = seed;
  return () => ((s = (s * 1664525 + 1013904223) % 4294967296) / 4294967296);
}

const DAY = 86_400_000;

// one demo user runs a dev copy that calls DeepSeek directly, another has had a few calls fail
const DIRECT: Record<string, number> = { [USERS[2].id]: 0.42 };
const FAILURES: Record<string, number> = { [USERS[3].id]: 3 };

function allRuns(): RunRow[] {
  const rand = rng(42);
  const rows: RunRow[] = [];
  let n = 0;
  for (const u of USERS) {
    for (let i = 0; i < u.runs; i++) {
      const ageMs = (i * 1.7 + rand() * 1.5) * DAY + rand() * 6 * 3_600_000;
      const prompt = Math.round(14_000 + rand() * 9_000);
      const completion = Math.round(2_500 + rand() * 7_500);
      // the newest run of the first two users never reached finalize: one is still going, one was abandoned
      const live = i === 0 && u === USERS[0] ? "running" : i === 0 && u === USERS[1] ? "unfinished" : null;
      const step = live === "running" ? "step3" : live === "unfinished" ? "step2" : "finalize";
      const original = TITLES[Math.floor(rand() * TITLES.length)];
      rows.push({
        run_key: `demo-${n++}`,
        install_id: u.id,
        user_label: u.label,
        title: live ? original : `${original} (Revised Outlook)`,
        doc_title: original,
        doc_key: original.toLowerCase(),
        status: live ?? (rand() > 0.93 ? "error" : "ok"),
        step,
        word_count: live ? null : Math.round(1_100 + rand() * 900),
        cost_usd: (prompt * 0.15 + completion * 0.6) / 1_000_000 * (1.6 + rand() * 1.4),
        duration_s: 40 + rand() * 110,
        prompt_tokens: prompt,
        completion_tokens: completion,
        city: u.city,
        region: u.region,
        country: u.country,
        ts: new Date(Date.now() - (live === "running" ? 3 * 60_000 : live === "unfinished" ? 2 * 3_600_000 : ageMs)).toISOString(),
      });
    }
  }
  return rows.sort((a, b) => b.ts.localeCompare(a.ts));
}

export function demoInstalls(): InstallRow[] {
  const runs = allRuns();
  return USERS.map((u) => {
    const mine = runs.filter((r) => r.install_id === u.id);
    return {
      install_id: u.id,
      label: u.label,
      current_name: u.name,
      previous_name: u.prev,
      last_seen: mine[0].ts,
      last_location: `${u.city}, ${u.country}`,
    };
  }).sort((a, b) => b.last_seen.localeCompare(a.last_seen));
}

const failedAt = () => Date.now() - 2 * 3_600_000;

export function demoLedger(): LedgerRow[] {
  const rows = new Map<string, LedgerRow>();
  const row = (install_id: string, person: string, day: string): LedgerRow => {
    const key = `${install_id}:${day}`;
    let r = rows.get(key);
    if (!r) {
      r = { install_id, person, day, cost: 0, tokens: 0, calls: 0, failed: 0, reported: 0, runs: 0 };
      rows.set(key, r);
    }
    return r;
  };
  const runs = allRuns();
  const counted = new Set<string>();
  for (const run of runs) {
    const r = row(run.install_id, run.user_label, istDay(new Date(run.ts)));
    r.cost += run.cost_usd ?? 0;
    r.reported += run.cost_usd ?? 0;
    r.tokens += (run.prompt_tokens ?? 0) + (run.completion_tokens ?? 0);
    r.calls += 11;
    const seen = `${run.install_id}:${istDay(new Date(run.ts))}:${run.doc_key}`;
    if (!counted.has(seen)) r.runs += 1;
    counted.add(seen);
  }
  for (const u of USERS) {
    if (DIRECT[u.id]) {
      const latest = runs.find((x) => x.install_id === u.id)!;
      row(u.id, u.label, istDay(new Date(latest.ts))).reported += DIRECT[u.id];
    }
    if (FAILURES[u.id]) {
      const r = row(u.id, u.label, istDay(new Date(failedAt())));
      r.calls += FAILURES[u.id];
      r.failed += FAILURES[u.id];
    }
  }
  return [...rows.values()].sort((a, b) => a.day.localeCompare(b.day));
}

export function demoRunCounts(range: DayRange): Map<string, number> {
  const out = new Map<string, number>();
  for (const d of foldDocuments(allRuns().filter((r) => inRange(istDay(new Date(r.ts)), range)))) {
    out.set(d.install_id, (out.get(d.install_id) ?? 0) + 1);
  }
  return out;
}

export function demoStats(): Stats {
  const week = Date.now() - 7 * DAY;
  const recent = allRuns().filter((r) => Date.parse(r.ts) > week);
  return { active_users: new Set(recent.map((r) => r.install_id)).size, calls_30m: 24, failed_30m: 1 };
}

export function demoInstallSpend(installId: string): InstallSpend {
  const mine = demoUserRuns(installId);
  return {
    total_cost: mine.reduce((s, r) => s + (r.cost_usd ?? 0), 0),
    total_tokens: mine.reduce((s, r) => s + (r.prompt_tokens ?? 0) + (r.completion_tokens ?? 0), 0),
    direct_cost: DIRECT[installId] ?? 0,
    failed_24h: FAILURES[installId] ?? 0,
  };
}

export function demoFailedCalls(filter: Selection, limit: number): FailedCallRow[] {
  const last = failedAt();
  const day = istDay(new Date(last));
  if (!inRange(day, filter)) return [];
  return USERS.filter((u) => FAILURES[u.id] && (!filter.user || u.label === filter.user))
    .map((u) => ({
      user_label: u.label,
      day,
      http_status: 402,
      count: FAILURES[u.id],
      first_ts: new Date(last - 4 * 60_000).toISOString(),
      last_ts: new Date(last).toISOString(),
    }))
    .slice(0, limit);
}

export function demoRecentRuns(limit: number, filter: Selection): DocumentRow[] {
  const runs = allRuns().filter((r) => inRange(istDay(new Date(r.ts)), filter) && (!filter.user || r.user_label === filter.user));
  return foldDocuments(runs).slice(0, limit);
}

const runsOf = (installId: string): RunRow[] => allRuns().filter((r) => r.install_id === installId);
export const demoUserRuns = (installId: string): DocumentRow[] => foldDocuments(runsOf(installId));
export const demoUserLabel = (installId: string): string => USERS.find((u) => u.id === installId)?.label ?? "";
export const demoUserNames = (installId: string): { current: string; previous: string } => {
  const u = USERS.find((x) => x.id === installId);
  return { current: u?.name ?? "", previous: u?.prev ?? "" };
};

export function demoUserLocations(installId: string): LocationRow[] {
  const u = USERS.find((x) => x.id === installId);
  if (!u) return [];
  const mine = runsOf(installId);
  const out: LocationRow[] = [{ city: u.city, region: u.region, country: u.country, visits: mine.length, last_seen: mine[0].ts }];
  if (u.country === "IN") out.push({ city: "Pune", region: "MH", country: "IN", visits: 2, last_seen: mine[mine.length - 1].ts });
  return out;
}

export function demoTokens(): TokenListRow[] {
  const runs = allRuns();
  return USERS.map((u, i) => {
    const mine = runs.filter((r) => r.install_id === u.id);
    const sum = (f: (r: RunRow) => boolean) => mine.filter(f).reduce((s, r) => s + (r.cost_usd ?? 0), 0);
    const today = new Date().toISOString().slice(0, 10);
    return {
      id: `${i + 1}0000000-aaaa-4bbb-8ccc-00000000000${i + 1}`,
      label: u.label,
      daily_budget_usd: i === 3 ? 0.05 : 5,
      created_at: new Date(Date.now() - (20 - i) * DAY).toISOString(),
      revoked_at: i === 4 ? new Date(Date.now() - 2 * DAY).toISOString() : null,
      last_used_at: mine[0].ts,
      calls: mine.length * 11,
      spend_today: i === 3 ? 0.062 : sum((r) => r.ts.startsWith(today)),
      spend_30d: sum(() => true),
      spend_total: sum(() => true),
    };
  });
}
