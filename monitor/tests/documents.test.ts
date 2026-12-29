import { describe, expect, it } from "vitest";
import { foldDocuments } from "@/lib/documents";
import type { RunRow } from "@/lib/events";

function run(over: Partial<RunRow>): RunRow {
  return {
    run_key: "r1",
    install_id: "i1",
    user_label: "Priya",
    title: "",
    doc_title: "Article",
    doc_key: "article",
    status: "ok",
    step: "finalize",
    word_count: null,
    cost_usd: null,
    duration_s: null,
    prompt_tokens: null,
    completion_tokens: null,
    city: "",
    region: "",
    country: "",
    ts: "2026-12-01T10:00:00Z",
    ...over,
  };
}

const at = (hour: number) => `2026-12-01T${String(hour).padStart(2, "0")}:00:00Z`;

describe("foldDocuments", () => {
  it("folds unsorted runs: latest run's identity, ok run's result, sums", () => {
    const [doc, ...rest] = foldDocuments([
      run({ run_key: "a", ts: at(9), status: "ok", title: "Generated", word_count: 1200, cost_usd: 0.1, duration_s: 10, first_ts: 100 }),
      run({ run_key: "b", ts: at(11), status: "unfinished", step: "step2", city: "Pune", cost_usd: "0.2" as unknown as number, first_ts: 200 }),
      run({ run_key: "c", ts: at(10), status: "error", duration_s: 5, prompt_tokens: 7, first_ts: 150 }),
    ]);
    expect(rest).toEqual([]);
    expect(doc).toMatchObject({
      attempts: 3,
      run_key: "b",
      city: "Pune",
      ts: at(11),
      status: "ok",
      step: "finalize",
      title: "Generated",
      word_count: 1200,
      duration_s: 15,
      prompt_tokens: 7,
      completion_tokens: null,
      first_ts: 100,
    });
    expect(doc.cost_usd).toBeCloseTo(0.3);
  });

  it("a latest running run wins over an earlier ok one", () => {
    const [doc] = foldDocuments([
      run({ ts: at(9), status: "ok", title: "Old" }),
      run({ ts: at(10), status: "running", step: "step3", title: "New" }),
    ]);
    expect(doc).toMatchObject({ status: "running", step: "step3", title: "New" });
  });

  it("without an ok run the latest status shows; sums of nothing are null", () => {
    const [doc] = foldDocuments([run({ ts: at(9), status: "unfinished" }), run({ ts: at(10), status: "error" })]);
    expect(doc).toMatchObject({ status: "error", cost_usd: null, duration_s: null, prompt_tokens: null });
  });

  it("keeps installs separate and the order in which documents first appear", () => {
    const docs = foldDocuments([
      run({ install_id: "i2" }),
      run({ install_id: "i1" }),
      run({ install_id: "i2", doc_key: "other" }),
      run({ install_id: "i2" }),
    ]);
    expect(docs.map((d) => [d.install_id, d.doc_key, d.attempts])).toEqual([
      ["i2", "article", 2],
      ["i1", "article", 1],
      ["i2", "other", 1],
    ]);
  });
});
