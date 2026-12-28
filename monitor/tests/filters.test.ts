import { describe, expect, it } from "vitest";
import { addDays, describeFilter, filterHref, istDay, parseFilter, periodDays, type Filter } from "@/lib/filters";

// Dec 28 in India
const NOW = new Date("2026-12-28T06:00:00Z");

describe("India days", () => {
  it("turns over at 18:30 UTC", () => {
    expect(istDay(new Date("2026-12-27T18:29:59Z"))).toBe("2026-12-27");
    expect(istDay(new Date("2026-12-27T18:30:00Z"))).toBe("2026-12-28");
  });

  it("adds days across month and year ends", () => {
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
  });

  it("gives each period", () => {
    expect(periodDays("today", NOW)).toEqual({ from: "2026-12-28", to: "2026-12-28" });
    expect(periodDays("yesterday", NOW)).toEqual({ from: "2026-12-27", to: "2026-12-27" });
    expect(periodDays("month", NOW)).toEqual({ from: "2026-12-01", to: "2026-12-28" });
    expect(periodDays("30d", NOW)).toEqual({ from: "2026-11-29", to: "2026-12-28" });
    expect(periodDays("all", NOW)).toEqual({ from: null, to: null });
  });

  it("handles the 1st of a month and yesterday across New Year", () => {
    const newYear = new Date("2026-12-31T18:30:00Z"); // Jan 1 in India
    expect(periodDays("month", newYear)).toEqual({ from: "2027-01-01", to: "2027-01-01" });
    expect(periodDays("yesterday", newYear)).toEqual({ from: "2026-12-31", to: "2026-12-31" });
  });
});

describe("parseFilter", () => {
  const parse = (p: Record<string, string | string[] | undefined>) => parseFilter(p, NOW);
  const all = { range: "all", from: null, to: null, user: "" };

  it("defaults to everything and ignores an unknown range", () => {
    expect(parse({})).toEqual(all);
    expect(parse({ range: "week", from: "2026-12-01" })).toEqual(all);
  });

  it("swaps a reversed custom range and reads dates without a range", () => {
    expect(parse({ from: "2026-12-09", to: "2026-12-03" })).toEqual({
      ...all, range: "custom", from: "2026-12-03", to: "2026-12-09",
    });
  });

  it("drops invalid dates", () => {
    expect(parse({ range: "custom", from: "2026-02-31", to: "nope" })).toEqual(all);
    expect(parse({ range: "custom", from: "2026-02-31", to: "2026-12-03" })).toEqual({
      ...all, range: "custom", to: "2026-12-03",
    });
  });

  it("clamps the future", () => {
    expect(parse({ from: "2026-12-20", to: "2027-05-01" }).to).toBe("2026-12-28");
    expect(parse({ from: "2027-01-01" })).toEqual(all);
  });

  it("takes the first of repeated values and cuts a long name", () => {
    expect(parse({ range: ["today", "all"] }).range).toBe("today");
    expect(parse({ user: `  ${"x".repeat(200)}  ` }).user).toHaveLength(120);
  });

  it("round-trips through filterHref", () => {
    const filters: Filter[] = [
      parse({}),
      parse({ range: "month", user: "Rupen (dev)" }),
      parse({ range: "custom", from: "2026-12-03", user: "Rupen (dev)" }),
      parse({ range: "custom", from: "2026-12-03", to: "2026-12-09" }),
    ];
    for (const f of filters) {
      const url = new URL(filterHref(f), "http://x");
      expect(parse(Object.fromEntries(url.searchParams))).toEqual(f);
    }
    expect(filterHref(filters[0])).toBe("/");
    expect(filterHref(filters[1])).toBe("/?range=month&user=Rupen+%28dev%29");
  });
});

describe("describeFilter", () => {
  const text = (p: Record<string, string>) => describeFilter(parseFilter(p, NOW), NOW);

  it("names the period", () => {
    expect(text({})).toBe("All time");
    expect(text({ range: "today" })).toBe("Today (Dec 28)");
    expect(text({ range: "month" })).toBe("This month (Dec 1 to Dec 28)");
    expect(text({ from: "2026-12-03", to: "2026-12-09" })).toBe("Dec 3 to Dec 9");
    expect(text({ from: "2026-12-03" })).toBe("From Dec 3");
    expect(text({ to: "2026-12-09" })).toBe("Until Dec 9");
    expect(text({ from: "2025-12-30", to: "2026-01-02" })).toBe("Dec 30, 2025 to Jan 2, 2026");
  });
});
