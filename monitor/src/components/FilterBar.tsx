"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";
import { filterHref, type Filter, type RangeKey } from "@/lib/filters";

const RANGES: Array<{ key: RangeKey; label: string }> = [
  { key: "today", label: "Today" },
  { key: "yesterday", label: "Yesterday" },
  { key: "month", label: "This month" },
  { key: "30d", label: "Last 30 days" },
  { key: "all", label: "All time" },
  { key: "custom", label: "Custom range" },
];

/** Person and period pickers for the Usage page.
 * The local state starts again from `filter` whenever the applied filter changes; the component stays
 * mounted, so keyboard focus is kept. */
export function FilterBar({ filter, people, maxDay }: { filter: Filter; people: string[]; maxDay: string }) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const applied = filter.range === "custom";
  const [user, setUser] = useState(filter.user);
  const [range, setRange] = useState<RangeKey>(filter.range);
  const [from, setFrom] = useState(applied ? (filter.from ?? "") : "");
  const [to, setTo] = useState(applied ? (filter.to ?? "") : "");

  const href = filterHref(filter);
  const [seen, setSeen] = useState(href);
  if (href !== seen) {
    setSeen(href);
    setUser(filter.user);
    setRange(filter.range);
    setFrom(applied ? (filter.from ?? "") : "");
    setTo(applied ? (filter.to ?? "") : "");
  }

  const go = (next: Parameters<typeof filterHref>[0]) =>
    startTransition(() => router.push(filterHref(next), { scroll: false }));

  return (
    <form
      className="filterbar"
      aria-busy={pending}
      onSubmit={(e) => {
        e.preventDefault();
        if (from || to) go({ range: "custom", from, to, user });
      }}
    >
      <label>
        User
        <select
          value={user}
          onChange={(e) => {
            setUser(e.target.value);
            go({ ...filter, user: e.target.value });
          }}
        >
          <option value="">Everyone</option>
          {people.map((person) => (
            <option key={person} value={person}>
              {person}
            </option>
          ))}
        </select>
      </label>
      <label>
        Period
        <select
          value={range}
          onChange={(e) => {
            const next = e.target.value as RangeKey;
            setRange(next);
            if (next !== "custom") go({ range: next, user });
          }}
        >
          {RANGES.map((r) => (
            <option key={r.key} value={r.key}>
              {r.label}
            </option>
          ))}
        </select>
      </label>
      {range === "custom" ? (
        <>
          <label>
            From
            <input type="date" max={maxDay} value={from} onChange={(e) => setFrom(e.target.value)} />
          </label>
          <label>
            To
            <input type="date" max={maxDay} value={to} onChange={(e) => setTo(e.target.value)} />
          </label>
          <button type="submit" disabled={!from && !to}>
            Apply
          </button>
        </>
      ) : null}
      {filter.range !== "all" || filter.user ? (
        <Link href="/" className="reset">
          Reset
        </Link>
      ) : null}
    </form>
  );
}
