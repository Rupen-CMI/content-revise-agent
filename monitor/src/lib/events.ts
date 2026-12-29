import { z } from "zod";
import { costByRun, type ProxyCall, type RunEvent } from "./attribution";
import { ensureSchema, getPool, q } from "./db";
import * as demo from "./demo";
import { foldDocuments, type DocumentRow } from "./documents";
import type { DayRange } from "./filters";
import type { LedgerRow } from "./ledger";
import { ensureProxySchema } from "./proxy-schema";

// ---------------------------------------------------------------- validation (ingest)

/** Free-text field: trim and truncate to `max` (cap, don't reject — a too-long
 * label/title should still be recorded, just shortened). Optional; defaults to "". */
function capped(max: number) {
  return z
    .string()
    .transform((s) => s.trim().slice(0, max))
    .default("");
}

// Accepts an ISO-8601 timestamp (what backend/telemetry.py sends) or an epoch
// number (seconds or ms); normalizes to ISO-8601 for the timestamptz column.
const tsSchema = z
  .union([z.string(), z.number()])
  .transform((v, ctx) => {
    const epoch = typeof v === "number" ? (v < 1e12 ? v * 1000 : v) : Date.parse(v);
    if (!Number.isFinite(epoch)) {
      ctx.addIssue({ code: z.ZodIssueCode.custom, message: "invalid timestamp" });
      return z.NEVER;
    }
    // a client clock can be a little fast, or forged: anything more than an hour ahead is recorded as "now"
    const now = Date.now();
    return new Date(epoch > now + 3_600_000 ? now : epoch).toISOString();
  });

/** A person's typed-in display name: control characters dropped, whitespace collapsed, trimmed, capped. */
function personName(max: number) {
  return z
    .string()
    // tabs/newlines become spaces first (a pasted name), then any remaining control character is dropped
    .transform((s) => s.replace(/\s+/g, " ").replace(/[\u0000-\u001f\u007f]/g, "").replace(/\s+/g, " ").trim().slice(0, max))
    .default("");
}

const baseFields = {
  event_id: z.string().trim().uuid().max(64),
  install_id: z.string().trim().min(8).max(64),
  user_label: capped(120),
  // The name the user typed into the agent. Carried by EVERY event so the dashboard heals itself if a
  // name_updated event was lost; the server only applies it when the event is the newest one seen.
  user_name: personName(60),
  app_version: capped(40),
  ts: tsSchema,
};

const runCompletedSchema = z.object({
  ...baseFields,
  type: z.literal("run_completed"),
  run_id: capped(64),
  title: capped(200),
  doc_title: capped(200),
  word_count: z.number().int().min(0).max(1_000_000).nullable().optional(),
  status: z.enum(["ok", "error"]),
  duration_s: z.number().min(0).max(2_592_000).nullable().optional(),
  cost_usd: z.number().min(0).max(1_000_000).nullable().optional(),
  prompt_tokens: z.number().int().min(0).max(1e12).nullable().optional(),
  completion_tokens: z.number().int().min(0).max(1e12).nullable().optional(),
  cached_tokens: z.number().int().min(0).max(1e12).nullable().optional(),
});

// A pipeline step ended (passed or failed). cost_usd / *_tokens are what THAT STEP added, not a running
// total, so the dashboard can simply sum every event of a run. Sent after each of steps 1-4, which is
// what lets a run abandoned halfway still show up with what it actually cost.
const runProgressSchema = z.object({
  ...baseFields,
  type: z.literal("run_progress"),
  run_id: capped(64),
  title: capped(200),
  doc_title: capped(200),
  step: capped(24),
  duration_s: z.number().min(0).max(2_592_000).nullable().optional(),
  cost_usd: z.number().min(0).max(1_000_000).nullable().optional(),
  prompt_tokens: z.number().int().min(0).max(1e12).nullable().optional(),
  completion_tokens: z.number().int().min(0).max(1e12).nullable().optional(),
  cached_tokens: z.number().int().min(0).max(1e12).nullable().optional(),
});

const appStartedSchema = z.object({
  ...baseFields,
  type: z.literal("app_started"),
});

// The user typed a new display name into the agent. Not stored in `events`; it only updates `installs`.
const nameUpdatedSchema = z.object({
  ...baseFields,
  type: z.literal("name_updated"),
});

export const ingestSchema = z.discriminatedUnion("type", [
  runCompletedSchema,
  runProgressSchema,
  appStartedSchema,
  nameUpdatedSchema,
]);

export type IngestEvent = z.infer<typeof ingestSchema>;
/** The event kinds that become rows in `events` (everything except name_updated). */
export type StoredEvent = Exclude<IngestEvent, { type: "name_updated" }>;

export const MIN_NAME_LENGTH = 2;

/** City/region/country derived by Vercel from the request edge; raw IP is never stored. */
export interface Location {
  city: string;
  region: string;
  country: string;
}

function safeDecode(value: string | null, cap: number): string {
  if (!value) return "";
  let out = value;
  try {
    out = decodeURIComponent(value); // x-vercel-ip-city arrives URL-encoded
  } catch {
    /* keep the raw value */
  }
  return out.slice(0, cap);
}

export function locationFromHeaders(headers: Headers): Location {
  return {
    city: safeDecode(headers.get("x-vercel-ip-city"), 100),
    region: safeDecode(headers.get("x-vercel-ip-country-region"), 100),
    country: safeDecode(headers.get("x-vercel-ip-country"), 8),
  };
}

/** Idempotent insert; returns true when the row was newly inserted. */
/**
 * Record the display name an install reports. Rule: when the name CHANGES, the old current_name moves
 * to previous_name and current_name becomes the new one; the very first name leaves previous_name empty.
 *
 * Every event carries the name and events can arrive late or twice (offline outbox, retries), so a name is
 * only applied when its event is NEWER than the one that set the stored name (name_updated_at). A repeat of
 * the current name just advances that timestamp, so a stale older rename arriving afterwards can't win.
 */
export async function upsertInstallName(installId: string, name: string, ts: string): Promise<void> {
  if (name.length < MIN_NAME_LENGTH) return; // events sent before the user has chosen a name carry ""
  await ensureSchema();
  await getPool().query(
    `INSERT INTO installs (install_id, current_name, name_updated_at)
     VALUES ($1, $2, $3)
     ON CONFLICT (install_id) DO UPDATE SET
       previous_name = CASE WHEN installs.current_name <> '' AND installs.current_name <> EXCLUDED.current_name
                            THEN installs.current_name ELSE installs.previous_name END,
       current_name = EXCLUDED.current_name,
       name_updated_at = EXCLUDED.name_updated_at
     WHERE installs.name_updated_at IS NULL OR EXCLUDED.name_updated_at > installs.name_updated_at`,
    [installId, name, ts],
  );
}

export async function insertEvent(event: StoredEvent, loc: Location): Promise<boolean> {
  await ensureSchema();
  const run = event.type === "run_completed" || event.type === "run_progress" ? event : null;
  const completed = event.type === "run_completed" ? event : null;
  const res = await getPool().query(
    `INSERT INTO events
       (event_id, type, install_id, user_label, app_version, ts, city, region, country,
        run_id, title, word_count, status, duration_s, cost_usd,
        prompt_tokens, completion_tokens, cached_tokens, step, doc_title)
     VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20)
     ON CONFLICT (event_id) DO NOTHING`,
    [
      event.event_id,
      event.type,
      event.install_id,
      event.user_label,
      event.app_version,
      event.ts,
      loc.city,
      loc.region,
      loc.country,
      run?.run_id ?? "",
      run?.title ?? "",
      completed?.word_count ?? null,
      completed?.status ?? null,
      run?.duration_s ?? null,
      run?.cost_usd ?? null,
      run?.prompt_tokens ?? null,
      run?.completion_tokens ?? null,
      run?.cached_tokens ?? null,
      event.type === "run_progress" ? event.step : completed ? "finalize" : "",
      run?.doc_title ?? "",
    ],
  );
  return (res.rowCount ?? 0) > 0;
}

// ---------------------------------------------------------------- dashboard queries

// A run is reported as a series of events that all share its run_id: one run_progress per pipeline step
// and a run_completed at the end. Each carries only the cost/tokens it ADDED, so a run's cost is simply the
// SUM over its events, a run abandoned after step 2 still counts what it spent, and a "Regenerate draft"
// (a second finalize on the same run) adds its cost to the same run instead of inflating the run count.
// (Events from before run_progress existed have one run_completed per run, which fits the same model.)
// Money comes from llm_calls, the proxy's own record of every call, which is authoritative: totals are summed
// from it directly, and a single run's cost is matched from it by install and time (see withProxyCost), with
// the app-reported sum used where that is higher. Run token counts are still the app's own report.
const RUN_EVENT = `type IN ('run_progress', 'run_completed')`;
const RUN_KEY = `COALESCE(NULLIF(run_id, ''), event_id)`;
/** A run's ORIGINAL article title (an aggregate over its events): the first one reported, as later events
 * carry the generated title. */
const ORIGINAL_TITLE = `COALESCE((ARRAY_AGG(doc_title ORDER BY ts) FILTER (WHERE doc_title <> ''))[1], (ARRAY_AGG(title ORDER BY ts) FILTER (WHERE title <> ''))[1], '')`;
/** A document is one original title of one install. An untitled run is a document of its own. */
const DOC_KEY = `COALESCE(NULLIF(btrim(lower(regexp_replace(doc_title, '[[:space:]]+', ' ', 'g'))), ''), run_key)`;
/** A run with no completion whose last event is older than this is shown as "unfinished", not "running". */
const RUNNING_WINDOW = `interval '30 minutes'`;
/** An llm_calls row that did not succeed. */
const FAILED = `http_status NOT BETWEEN 200 AND 299`;
/**
 * "Direct" spend is what an install reported over and above what the proxy recorded for it (a dev machine
 * calling DeepSeek directly): per install, d = SUM(events.cost_usd) - SUM(llm_calls.cost_usd), and direct
 * is d when d > DIRECT_MIN_USD, else 0. Smaller differences are client clock/price drift, not real calls.
 */
const DIRECT_MIN_USD = 0.05;
/** SQL for the rule above; both arguments are fixed column expressions from this file. */
function directSql(reported: string, proxied: string): string {
  return `CASE WHEN ${reported} - ${proxied} > ${DIRECT_MIN_USD} THEN ${reported} - ${proxied} ELSE 0 END`;
}

/**
 * Who each install belongs to: its MOST-USED label, not the latest one, because a test PC sometimes runs a
 * build issued to someone else.
 */
const PEOPLE_SQL = `SELECT install_id, mode() WITHIN GROUP (ORDER BY user_label) AS person FROM events WHERE user_label <> '' GROUP BY install_id`;

/** `column` falls on an India day between the two date parameters (inclusive; a null parameter = no limit). */
function rangeSql(column: string, from: number, to: number): string {
  return `($${from}::date IS NULL OR ${column} >= ($${from}::date::timestamp AT TIME ZONE 'Asia/Kolkata')) AND ($${to}::date IS NULL OR ${column} < (($${to}::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata'))`;
}

/** A period and a person ("" = everyone). */
export interface Selection extends DayRange {
  user: string;
}

const EVERYTHING: Selection = { from: null, to: null, user: "" };

export type RunStatus = "ok" | "error" | "running" | "unfinished";

export interface InstallRow {
  install_id: string;
  /** the person this install belongs to (see PEOPLE_SQL) */
  label: string;
  /** the name the user typed into the agent; previous_name is the one it replaced ('' until they rename) */
  current_name: string;
  previous_name: string;
  last_seen: string;
  last_location: string | null;
}

export async function listInstalls(): Promise<InstallRow[]> {
  if (demo.demoEnabled()) return demo.demoInstalls();
  await ensureSchema();
  return q<InstallRow>(`
    WITH people AS (${PEOPLE_SQL})
    SELECT e.install_id,
           COALESCE((SELECT p.person FROM people p WHERE p.install_id = e.install_id), '') AS label,
           COALESCE((SELECT i.current_name FROM installs i WHERE i.install_id = e.install_id), '') AS current_name,
           COALESCE((SELECT i.previous_name FROM installs i WHERE i.install_id = e.install_id), '') AS previous_name,
           MAX(e.ts) AS last_seen,
           (SELECT CASE WHEN e3.city <> '' AND e3.country <> '' THEN e3.city || ', ' || e3.country
                        WHEN e3.city <> '' THEN e3.city
                        ELSE e3.country END
              FROM events e3
             WHERE e3.install_id = e.install_id AND (e3.city <> '' OR e3.country <> '')
             ORDER BY e3.ts DESC LIMIT 1) AS last_location
      FROM events e
     GROUP BY e.install_id
     ORDER BY MAX(e.ts) DESC
  `);
}

/** One row per install, person and India day: the money, calls and documents that filters are summed from. */
export async function ledger(): Promise<LedgerRow[]> {
  if (demo.demoEnabled()) return demo.demoLedger();
  await Promise.all([ensureSchema(), ensureProxySchema()]);
  // calls and events are each folded to one row per install, person and day BEFORE joining, so no sum is multiplied
  return q<LedgerRow>(`
    WITH people AS (${PEOPLE_SQL}),
    c AS (
      SELECT l.install_id,
             COALESCE(p.person, t.label) AS person,
             (l.ts AT TIME ZONE 'Asia/Kolkata')::date AS day,
             SUM(cost_usd) AS cost,
             SUM(prompt_tokens + completion_tokens)::float8 AS tokens,
             COUNT(*)::int AS calls,
             COUNT(*) FILTER (WHERE ${FAILED})::int AS failed
        FROM llm_calls l
        JOIN install_tokens t ON t.id = l.token_id
        LEFT JOIN people p ON p.install_id = l.install_id
       GROUP BY 1, 2, 3
    ),
    r AS (
      SELECT install_id, run_key, ${DOC_KEY} AS doc_key
        FROM (SELECT install_id, ${RUN_KEY} AS run_key, ${ORIGINAL_TITLE} AS doc_title
                FROM events WHERE ${RUN_EVENT} GROUP BY 1, 2) x
    ),
    e AS (
      SELECT ev.install_id,
             COALESCE(p.person, '') AS person,
             (ev.ts AT TIME ZONE 'Asia/Kolkata')::date AS day,
             SUM(cost_usd) AS reported,
             COUNT(DISTINCT r.doc_key)::int AS runs
        FROM events ev
        JOIN r ON r.install_id = ev.install_id AND r.run_key = ${RUN_KEY}
        LEFT JOIN people p ON p.install_id = ev.install_id
       WHERE ${RUN_EVENT}
       GROUP BY 1, 2, 3
    )
    SELECT COALESCE(c.install_id, e.install_id) AS install_id,
           COALESCE(c.person, e.person) AS person,
           COALESCE(c.day, e.day)::text AS day,
           COALESCE(c.cost, 0)::float8 AS cost,
           COALESCE(c.tokens, 0)::float8 AS tokens,
           COALESCE(c.calls, 0)::int AS calls,
           COALESCE(c.failed, 0)::int AS failed,
           COALESCE(e.reported, 0)::float8 AS reported,
           COALESCE(e.runs, 0)::int AS runs
      FROM c
      FULL OUTER JOIN e ON e.install_id = c.install_id AND e.person = c.person AND e.day = c.day
     ORDER BY day
  `);
}

/** Documents per install, over the runs whose LAST event falls in the range; a document is counted once. */
export async function runCounts(range: DayRange): Promise<Map<string, number>> {
  if (demo.demoEnabled()) return demo.demoRunCounts(range);
  await ensureSchema();
  const rows = await q<{ install_id: string; runs: number }>(
    `SELECT install_id, COUNT(DISTINCT ${DOC_KEY})::int AS runs
       FROM (SELECT install_id, ${RUN_KEY} AS run_key, ${ORIGINAL_TITLE} AS doc_title, MAX(ts) AS last
               FROM events WHERE ${RUN_EVENT} GROUP BY 1, 2) x
      WHERE ${rangeSql("x.last", 1, 2)}
      GROUP BY 1`,
    [range.from, range.to],
  );
  return new Map(rows.map((r) => [r.install_id, r.runs]));
}

export interface Stats {
  active_users: number;
  calls_30m: number;
  failed_30m: number;
}

export async function dashboardStats(): Promise<Stats> {
  if (demo.demoEnabled()) return demo.demoStats();
  await Promise.all([ensureSchema(), ensureProxySchema()]);
  const rows = await q<Stats>(`
    SELECT (SELECT COUNT(DISTINCT install_id) FROM events
              WHERE ts > now() - interval '7 days')::int AS active_users,
           (SELECT COUNT(*) FROM llm_calls WHERE ts > now() - interval '30 minutes')::int AS calls_30m,
           (SELECT COUNT(*) FROM llm_calls WHERE ${FAILED} AND ts > now() - interval '30 minutes')::int AS failed_30m
  `);
  return rows[0];
}

/** Calls are failing right now: at least 5 in the last 30 minutes, and more than half of all of them. */
export function outageNow(s: Pick<Stats, "calls_30m" | "failed_30m">): boolean {
  return s.failed_30m >= 5 && s.failed_30m * 2 > s.calls_30m;
}

export interface InstallSpend {
  total_cost: number;
  total_tokens: number;
  direct_cost: number;
  failed_24h: number;
}

export async function installSpend(installId: string): Promise<InstallSpend> {
  if (demo.demoEnabled()) return demo.demoInstallSpend(installId);
  await Promise.all([ensureSchema(), ensureProxySchema()]);
  const rows = await q<InstallSpend>(
    `SELECT p.total_cost, p.total_tokens,
            ${directSql("r.cost", "p.total_cost")} AS direct_cost,
            p.failed_24h
       FROM (SELECT COALESCE(SUM(cost_usd), 0) AS total_cost,
                    COALESCE(SUM(prompt_tokens + completion_tokens), 0)::float8 AS total_tokens,
                    COUNT(*) FILTER (WHERE ${FAILED} AND ts > now() - interval '24 hours')::int AS failed_24h
               FROM llm_calls WHERE install_id = $1) p
      CROSS JOIN (SELECT COALESCE(SUM(cost_usd), 0) AS cost FROM events
                   WHERE ${RUN_EVENT} AND install_id = $1) r`,
    [installId],
  );
  return rows[0] ?? { total_cost: 0, total_tokens: 0, direct_cost: 0, failed_24h: 0 };
}

export interface FailedCallRow {
  user_label: string;
  /** India time (Asia/Kolkata) */
  day: string;
  http_status: number;
  count: number;
  first_ts: string;
  last_ts: string;
}

export async function failedCalls(filter: Selection, limit = 50): Promise<FailedCallRow[]> {
  if (demo.demoEnabled()) return demo.demoFailedCalls(filter, limit);
  await Promise.all([ensureSchema(), ensureProxySchema()]);
  return q<FailedCallRow>(
    `WITH people AS (${PEOPLE_SQL})
     SELECT COALESCE(p.person, t.label) AS user_label,
            (c.ts AT TIME ZONE 'Asia/Kolkata')::date::text AS day,
            c.http_status,
            COUNT(*)::int AS count,
            MIN(c.ts) AS first_ts,
            MAX(c.ts) AS last_ts
       FROM llm_calls c
       JOIN install_tokens t ON t.id = c.token_id
       LEFT JOIN people p ON p.install_id = c.install_id
      WHERE c.${FAILED} AND ${rangeSql("c.ts", 1, 2)}
        AND ($3::text = '' OR COALESCE(p.person, t.label) = $3::text)
      GROUP BY 1, 2, 3
      ORDER BY MAX(c.ts) DESC
      LIMIT $4`,
    [filter.from, filter.to, filter.user, limit],
  );
}

/** One row per run, folded from all of that run's events. */
export interface RunRow {
  run_key: string;
  install_id: string;
  user_label: string;
  title: string;
  /** the original article title, and the normalized form that identifies the document */
  doc_title: string;
  doc_key: string;
  /** ok / error once finalized; running / unfinished while it has no completion (see RUNNING_WINDOW) */
  status: RunStatus;
  /** the last pipeline step reported: step1..step4, or finalize */
  step: string;
  word_count: number | null;
  /** the higher of the proxy calls matched to the run and the app-reported sum; null if there is neither */
  cost_usd: number | null;
  duration_s: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  city: string;
  region: string;
  country: string;
  /** time of the run's latest event */
  ts: string;
  /** time of the run's earliest event, epoch seconds */
  first_ts?: number;
}

// One row per run; the limit counts documents, so every run of a listed document is returned.
// `$where` is a fixed SQL fragment from this file (never user input); values go through parameters.
function runRowsSql(where: string, limitParam: string, having = ""): string {
  return `
    WITH runs AS (
    SELECT ${RUN_KEY} AS run_key,
           install_id,
           COALESCE((ARRAY_AGG(user_label ORDER BY ts DESC) FILTER (WHERE user_label <> ''))[1], '') AS user_label,
           COALESCE((ARRAY_AGG(title ORDER BY ts DESC) FILTER (WHERE title <> ''))[1], '') AS title,
           CASE WHEN BOOL_OR(type = 'run_completed')
                  THEN COALESCE((ARRAY_AGG(status ORDER BY ts DESC) FILTER (WHERE type = 'run_completed'))[1], 'ok')
                WHEN MAX(ts) > now() - ${RUNNING_WINDOW} THEN 'running'
                ELSE 'unfinished' END AS status,
           COALESCE((ARRAY_AGG(step ORDER BY ts DESC))[1], '') AS step,
           MAX(word_count) AS word_count,
           SUM(cost_usd)::float8 AS cost_usd,
           MAX(duration_s) AS duration_s,
           SUM(prompt_tokens)::float8 AS prompt_tokens,
           SUM(completion_tokens)::float8 AS completion_tokens,
           (ARRAY_AGG(city ORDER BY ts DESC))[1] AS city,
           (ARRAY_AGG(region ORDER BY ts DESC))[1] AS region,
           (ARRAY_AGG(country ORDER BY ts DESC))[1] AS country,
           MAX(ts) AS ts,
           EXTRACT(EPOCH FROM MIN(ts))::float8 AS first_ts,
           ${ORIGINAL_TITLE} AS doc_title
      FROM events
     WHERE ${RUN_EVENT}${where}
     GROUP BY 1, install_id${having}
    ),
    keyed AS (SELECT runs.*, ${DOC_KEY} AS doc_key FROM runs),
    dated AS (SELECT keyed.*, MAX(ts) OVER (PARTITION BY install_id, doc_key) AS doc_ts FROM keyed),
    ranked AS (SELECT dated.*, DENSE_RANK() OVER (ORDER BY doc_ts DESC, install_id, doc_key) AS doc_rank FROM dated)
    SELECT * FROM ranked
     WHERE doc_rank <= ${limitParam}
     ORDER BY doc_rank, ts DESC`;
}

/** Sets each row's cost from the proxy's record of the calls made while that document was being worked on. */
async function withProxyCost(rows: RunRow[]): Promise<RunRow[]> {
  if (rows.length === 0) return rows;
  await ensureProxySchema();
  const installs = [...new Set(rows.map((r) => r.install_id))];
  // two hours before the earliest report: the first step's calls end before it is reported
  const since = Math.min(...rows.map((r) => r.first_ts!)) - 7200;
  const [events, calls] = await Promise.all([
    q<RunEvent>(
      // a day further back, so the clock correction and the preceding run are known for the earliest calls
      `SELECT install_id, ${RUN_KEY} AS run_key, step,
              EXTRACT(EPOCH FROM ts)::float8 AS ts,
              EXTRACT(EPOCH FROM created_at)::float8 AS created_at,
              duration_s
         FROM events
        WHERE install_id = ANY($1) AND ${RUN_EVENT} AND ts > to_timestamp($2)`,
      [installs, since - 86400],
    ),
    q<ProxyCall>(
      `SELECT install_id, EXTRACT(EPOCH FROM ts)::float8 AS ts, cost_usd
         FROM llm_calls
        WHERE install_id = ANY($1) AND cost_usd > 0 AND ts > to_timestamp($2)`,
      [installs, since],
    ),
  ]);
  const matched = costByRun(events, calls);
  return rows.map((row) => {
    const cost = matched.get(`${row.install_id}:${row.run_key}`) ?? 0;
    // Reported money was certainly spent, so the higher figure is right. This also keeps the cost of a
    // machine that calls DeepSeek directly and has no proxy calls.
    return cost > (row.cost_usd ?? 0) ? { ...row, cost_usd: cost } : row;
  });
}

export async function recentRuns(limit = 30, filter: Selection = EVERYTHING): Promise<DocumentRow[]> {
  if (demo.demoEnabled()) return demo.demoRecentRuns(limit, filter);
  await ensureSchema();
  const params: unknown[] = [filter.from, filter.to];
  let where = "";
  if (filter.user) {
    params.push(filter.user);
    where = ` AND install_id IN (SELECT install_id FROM (${PEOPLE_SQL}) p WHERE p.person = $${params.length})`;
  }
  params.push(limit);
  // the range is on each run's last event (HAVING): filtering single events would cut a run's cost
  const having = ` HAVING ${rangeSql("MAX(ts)", 1, 2)}`;
  const rows = await withProxyCost(await q<RunRow>(runRowsSql(where, `$${params.length}`, having), params));
  if (rows.length === 0) return [];
  const people = await q<{ install_id: string; person: string }>(PEOPLE_SQL);
  const person = new Map(people.map((p) => [p.install_id, p.person]));
  return foldDocuments(rows.map((r) => ({ ...r, user_label: person.get(r.install_id) ?? r.user_label })));
}

export interface DailyCost {
  day: string;
  cost: number;
  runs: number;
}

export async function userRuns(installId: string, limit = 100): Promise<DocumentRow[]> {
  if (demo.demoEnabled()) return demo.demoUserRuns(installId).slice(0, limit);
  await ensureSchema();
  return foldDocuments(await withProxyCost(await q<RunRow>(runRowsSql(" AND install_id = $1", "$2"), [installId, limit])));
}

export interface LocationRow {
  city: string;
  region: string;
  country: string;
  visits: number;
  last_seen: string;
}

export async function userLocations(installId: string, limit = 50): Promise<LocationRow[]> {
  if (demo.demoEnabled()) return demo.demoUserLocations(installId);
  await ensureSchema();
  return q<LocationRow>(
    `SELECT city, region, country, COUNT(*)::int AS visits, MAX(ts) AS last_seen
       FROM events
      WHERE install_id = $1
      GROUP BY city, region, country
      ORDER BY MAX(ts) DESC
      LIMIT $2`,
    [installId, limit],
  );
}

export async function userLabel(installId: string): Promise<string> {
  if (demo.demoEnabled()) return demo.demoUserLabel(installId);
  await ensureSchema();
  const rows = await q<{ label: string }>(
    `SELECT user_label AS label FROM events
      WHERE install_id = $1 AND user_label <> ''
      ORDER BY ts DESC LIMIT 1`,
    [installId],
  );
  return rows[0]?.label ?? "";
}

export interface InstallNames {
  current: string;
  previous: string;
}

export async function userNames(installId: string): Promise<InstallNames> {
  if (demo.demoEnabled()) return demo.demoUserNames(installId);
  await ensureSchema();
  const rows = await q<{ current_name: string; previous_name: string }>(
    `SELECT current_name, previous_name FROM installs WHERE install_id = $1`,
    [installId],
  );
  return { current: rows[0]?.current_name ?? "", previous: rows[0]?.previous_name ?? "" };
}
