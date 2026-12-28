/** Matches the proxy's llm_calls to documents (runs) by install and time. People work on one document at a time. */

/** Times are epoch SECONDS. ts = client clock, created_at = server clock. */
export interface RunEvent {
  install_id: string;
  run_key: string;
  step: string;
  ts: number;
  created_at: number;
  duration_s: number | null;
}

/** ts = server clock, when the call ended. */
export interface ProxyCall {
  install_id: string;
  ts: number;
  cost_usd: number;
}

/** Leeway between a call ending and the report that covers it. */
const SLACK = 3;

function median(values: number[]): number {
  const s = [...values].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

function byInstall<T extends { install_id: string }>(items: T[]): Map<string, T[]> {
  const out = new Map<string, T[]>();
  for (const item of items) {
    const list = out.get(item.install_id);
    if (list) list.push(item);
    else out.set(item.install_id, [item]);
  }
  return out;
}

/** Events moved onto the server clock, oldest first. */
function onServerClock(events: RunEvent[]) {
  // Client clocks are off by minutes. The per-day median follows a clock that gets corrected, and is not
  // moved by the odd event that was delivered late (outbox retry).
  const day = (e: RunEvent) => Math.floor(e.ts / 86400);
  const delays = new Map<number, number[]>();
  for (const e of events) {
    const list = delays.get(day(e));
    if (list) list.push(e.created_at - e.ts);
    else delays.set(day(e), [e.created_at - e.ts]);
  }
  const skew = new Map([...delays].map(([d, list]) => [d, median(list)]));
  return events.map((e) => ({ ...e, t: e.ts + skew.get(day(e))! })).sort((a, b) => a.t - b.t);
}

/** Cost per run, keyed by `${install_id}:${run_key}`. */
export function costByRun(events: RunEvent[], calls: ProxyCall[]): Map<string, number> {
  const out = new Map<string, number>();
  const callsBy = byInstall(calls);
  for (const [installId, installEvents] of byInstall(events)) {
    const timeline = onServerClock(installEvents);
    for (const call of callsBy.get(installId) ?? []) {
      // binary search: the first report at or after the call
      let lo = 0;
      let hi = timeline.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (timeline[mid].t >= call.ts - SLACK) hi = mid;
        else lo = mid + 1;
      }
      const next = timeline[lo];
      const prev = timeline[lo - 1];
      // A step reports when it ends, so a call normally belongs to the next report. A step1 report starts a
      // new document: a call from before step1 began is leftover work of the previous (abandoned) one.
      const useNext =
        next && (next.step !== "step1" || call.ts >= next.t - (next.duration_s ?? 0) - SLACK);
      const owner = useNext ? next : prev;
      if (!owner) continue;
      const key = `${installId}:${owner.run_key}`;
      out.set(key, (out.get(key) ?? 0) + call.cost_usd);
    }
  }
  return out;
}
