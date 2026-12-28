import { describe, expect, it } from "vitest";
import { fmtCostShort, fmtCount, fmtHttpError, fmtRunStatus, fmtStep, fmtTime, fmtWhen } from "@/lib/format";

describe("fmtCostShort", () => {
  it("shows two decimals with thousands separators from a cent up", () => {
    expect(fmtCostShort(0.01)).toBe("$0.01");
    expect(fmtCostShort(3.14159)).toBe("$3.14");
    expect(fmtCostShort("1234.5")).toBe("$1,234.50");
  });

  it("keeps the precision of small amounts", () => {
    expect(fmtCostShort(0.0042)).toBe("$0.0042");
  });

  it("shows zero for nothing", () => {
    expect(fmtCostShort(0)).toBe("$0.00");
    expect(fmtCostShort(null)).toBe("$0.00");
    expect(fmtCostShort(undefined, { currency: "INR", rate: 90 })).toBe("\u20b90.00");
  });

  it("decides on the converted value", () => {
    expect(fmtCostShort(0.001, { currency: "INR", rate: 90 })).toBe("\u20b90.09");
    expect(fmtCostShort(100, { currency: "INR", rate: 90 })).toBe("\u20b99,000.00");
  });
});

describe("fmtCount", () => {
  it("separates thousands and treats missing as zero", () => {
    expect(fmtCount(1234567)).toBe("1,234,567");
    expect(fmtCount(7)).toBe("7");
    expect(fmtCount(undefined)).toBe("0");
    expect(fmtCount(null)).toBe("0");
  });
});

describe("fmtHttpError", () => {
  it("names the known statuses", () => {
    expect(fmtHttpError(502)).toBe("AI service unavailable");
    expect(fmtHttpError(504)).toBe("Timed out");
    expect(fmtHttpError(429)).toBe("Too many requests");
    expect(fmtHttpError(400)).toBe("Request rejected");
    expect(fmtHttpError(500)).toBe("Error");
  });
});

describe("fmtStep", () => {
  it("labels the pipeline steps", () => {
    expect(fmtStep("step1")).toBe("Step 1");
    expect(fmtStep("step4")).toBe("Step 4");
    expect(fmtStep("finalize")).toBe("Finalize");
    expect(fmtStep("")).toBe("");
    expect(fmtStep(null)).toBe("");
  });
});

describe("fmtRunStatus", () => {
  it("finished runs keep the plain ok / error badges", () => {
    expect(fmtRunStatus("ok", "finalize")).toEqual({ cls: "ok", text: "ok" });
    expect(fmtRunStatus("error", "finalize")).toEqual({ cls: "error", text: "error" });
  });

  it("a run that never finalized says how far it got", () => {
    expect(fmtRunStatus("unfinished", "step2")).toEqual({ cls: "unfinished", text: "unfinished · Step 2" });
    expect(fmtRunStatus("running", "step3")).toEqual({ cls: "running", text: "running · Step 3" });
  });

  it("copes with a missing step", () => {
    expect(fmtRunStatus("unfinished", "")).toEqual({ cls: "unfinished", text: "unfinished" });
  });
});

describe("fmtTime", () => {
  it("shows times in India Standard Time (UTC+5:30)", () => {
    expect(fmtTime("2026-11-02T13:49:00Z")).toBe("2026-11-02 19:19 IST");
  });

  it("rolls over to the next day when the offset crosses midnight", () => {
    expect(fmtTime("2026-11-02T19:00:00Z")).toBe("2026-11-03 00:30 IST");
  });

  it("shows a dash for a missing or invalid time", () => {
    expect(fmtTime(null)).toBe("—");
    expect(fmtTime("not a date")).toBe("—");
  });
});

describe("fmtWhen", () => {
  const now = new Date("2026-12-28T12:00:00Z");

  it("shows day and India time without the year in the current year", () => {
    expect(fmtWhen("2026-12-28T10:18:00Z", now)).toBe("Dec 28, 15:48");
  });

  it("moves to the next day at India midnight", () => {
    expect(fmtWhen("2026-12-27T18:29:00Z", now)).toBe("Dec 27, 23:59");
    expect(fmtWhen("2026-12-27T18:30:00Z", now)).toBe("Dec 28, 00:00");
  });

  it("adds the year when it differs from the current India year", () => {
    expect(fmtWhen("2025-12-28T10:18:00Z", now)).toBe("Dec 28, 2025, 15:48");
    expect(fmtWhen("2025-12-31T18:30:00Z", now)).toBe("Jan 1, 00:00");
    expect(fmtWhen("2026-12-28T10:18:00Z", new Date("2026-12-31T18:30:00Z"))).toBe("Dec 28, 2026, 15:48");
  });

  it("shows a dash for a missing or invalid time", () => {
    expect(fmtWhen(null, now)).toBe("—");
    expect(fmtWhen(undefined, now)).toBe("—");
    expect(fmtWhen("not a date", now)).toBe("—");
  });
});
