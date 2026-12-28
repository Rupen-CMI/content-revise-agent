import Link from "next/link";
import { filterHref, type Filter, type RangeKey } from "@/lib/filters";

export interface PeriodCard {
  key: Exclude<RangeKey, "custom">;
  label: string;
  cost: string;
  direct: string | null;
}

/** Person and period pickers for the Usage page. Plain links and a GET form, so no client JavaScript. */
export function FilterBar({
  filter,
  people,
  periods,
  maxDay,
}: {
  filter: Filter;
  people: string[];
  periods: PeriodCard[];
  maxDay: string;
}) {
  const custom = filter.range === "custom";
  return (
    <div className="filters">
      <nav className="pills" aria-label="Person">
        {["", ...people].map((person) => (
          <Link
            key={person}
            className="pill"
            href={filterHref({ ...filter, user: person })}
            aria-current={filter.user === person ? "true" : undefined}
          >
            {person || "Everyone"}
          </Link>
        ))}
      </nav>

      <div className="stats">
        {periods.map((p) => (
          <Link
            key={p.key}
            className="stat stat-link"
            href={filterHref({ range: p.key, user: filter.user })}
            aria-current={filter.range === p.key ? "true" : undefined}
          >
            <div className="label">{p.label}</div>
            <div className="value">{p.cost}</div>
            {p.direct ? <small className="muted">+ {p.direct} direct</small> : null}
          </Link>
        ))}
      </div>

      {/* keyed so the date inputs take the new filter's values after a navigation */}
      <form
        key={[filter.range, filter.from, filter.to, filter.user].join("|")}
        method="get"
        action="/"
        className="range-form"
      >
        <input type="hidden" name="range" value="custom" />
        {filter.user ? <input type="hidden" name="user" value={filter.user} /> : null}
        <label>
          From <input type="date" name="from" max={maxDay} defaultValue={custom ? (filter.from ?? "") : ""} />
        </label>
        <label>
          To <input type="date" name="to" max={maxDay} defaultValue={custom ? (filter.to ?? "") : ""} />
        </label>
        <button type="submit">Apply</button>
        {filter.range !== "all" || filter.user ? <Link href="/">Clear filters</Link> : null}
      </form>
    </div>
  );
}
