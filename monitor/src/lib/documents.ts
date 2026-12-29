import type { RunRow } from "./events";

/** One original article of one install; `attempts` is how many runs went into it. */
export type DocumentRow = RunRow & { attempts: number };

const time = (r: RunRow) => new Date(r.ts).getTime();

/** Sum of the non-null values (pg may return strings); null only if all are null. */
function sum(values: Array<number | string | null>): number | null {
  const present = values.filter((v) => v !== null && v !== undefined);
  return present.length ? present.reduce<number>((s, v) => s + Number(v), 0) : null;
}

/** Folds runs into documents (same install and doc_key), keeping the order in which documents first appear. */
export function foldDocuments(runs: RunRow[]): DocumentRow[] {
  const groups = new Map<string, RunRow[]>();
  for (const run of runs) {
    const key = JSON.stringify([run.install_id, run.doc_key]);
    const group = groups.get(key);
    if (group) group.push(run);
    else groups.set(key, [run]);
  }
  return [...groups.values()].map((group) => {
    const newestFirst = [...group].sort((a, b) => time(b) - time(a));
    const latest = newestFirst[0];
    const ok = newestFirst.find((r) => r.status === "ok");
    const shown = latest.status !== "running" && ok ? ok : latest;
    const firsts = group.flatMap((r) => (r.first_ts === undefined ? [] : [Number(r.first_ts)]));
    return {
      ...latest,
      status: shown.status,
      step: shown.step,
      title: shown.title,
      word_count: shown.word_count,
      cost_usd: sum(group.map((r) => r.cost_usd)),
      duration_s: sum(group.map((r) => r.duration_s)),
      prompt_tokens: sum(group.map((r) => r.prompt_tokens)),
      completion_tokens: sum(group.map((r) => r.completion_tokens)),
      first_ts: firsts.length ? Math.min(...firsts) : undefined,
      attempts: group.length,
    };
  });
}
