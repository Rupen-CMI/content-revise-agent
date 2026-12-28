import { describe, expect, it } from "vitest";
import { costByRun, type ProxyCall, type RunEvent } from "@/lib/attribution";

const T = 20_000 * 86400 + 3600; // an hour into a day, so offsets stay on that day

function ev(run_key: string, step: string, at: number, extra: Partial<RunEvent> = {}): RunEvent {
  return { install_id: "i1", run_key, step, ts: T + at, created_at: T + at, duration_s: 60, ...extra };
}
function call(at: number, cost_usd = 1, install_id = "i1"): ProxyCall {
  return { install_id, ts: T + at, cost_usd };
}
const run = (events: RunEvent[], calls: ProxyCall[]) => Object.fromEntries(costByRun(events, calls));

describe("costByRun", () => {
  it("gives a call made before a step's report to that run", () => {
    expect(run([ev("A", "step1", 100), ev("A", "step2", 300)], [call(250)])).toEqual({ "i1:A": 1 });
  });

  it("keeps topic-step calls after run A's reports event on A when run B's step1 follows", () => {
    const events = [ev("A", "reports", 100), ev("B", "step1", 1000)];
    expect(run(events, [call(200, 2), call(300, 3)])).toEqual({ "i1:A": 5 });
  });

  it("gives a call inside step1's duration to that run", () => {
    const events = [ev("A", "reports", 100), ev("B", "step1", 1000)];
    expect(run(events, [call(950)])).toEqual({ "i1:B": 1 });
  });

  it("gives calls after the last event to the last run", () => {
    expect(run([ev("A", "step1", 100), ev("B", "step1", 1000)], [call(5000)])).toEqual({ "i1:B": 1 });
  });

  it("leaves a call before any event and outside step1's duration unassigned", () => {
    expect(run([ev("A", "step1", 1000)], [call(100)])).toEqual({});
  });

  it("corrects a client clock that is 14 minutes off", () => {
    const off = 14 * 60;
    const events = [
      ev("A", "step2", 100, { ts: T + 100 - off }),
      ev("B", "step2", 500, { ts: T + 500 - off }),
    ];
    expect(run(events, [call(50, 1), call(400, 2)])).toEqual({ "i1:A": 1, "i1:B": 2 });
  });

  it("does not let one late-delivered event shift the others", () => {
    const events = [
      ev("A", "step2", 100),
      ev("A", "step3", 200, { created_at: T + 5000 }),
      ev("B", "step2", 500),
    ];
    expect(run(events, [call(90, 1), call(190, 2), call(400, 4)])).toEqual({ "i1:A": 3, "i1:B": 4 });
  });

  it("never mixes two installs", () => {
    const events = [ev("A", "step2", 100), ev("A", "step2", 200, { install_id: "i2" })];
    expect(run(events, [call(150, 1), call(50, 2, "i2"), call(50, 4, "i3")])).toEqual({ "i1:A": 1, "i2:A": 2 });
  });
});
