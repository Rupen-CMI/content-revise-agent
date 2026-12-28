"use client";

import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { axisCost, shortDay, type ChartPoint } from "@/lib/chart";
import { fmtMoney, type Currency } from "@/lib/currency";

// Colours come from the theme tokens through CSS (see ".cost-chart" in globals.css), so the chart
// follows light/dark without any JavaScript. `data` is already converted to `currency`.

function Tip({ active, payload, currency }: { active?: boolean; payload?: ReadonlyArray<{ payload: ChartPoint }>; currency: Currency }) {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload;
  return (
    <div className="chart-tip">
      <div className="chart-tip-day">{shortDay(p.day)}</div>
      <div className="chart-tip-row">
        <span>Cost</span>
        <strong>{fmtMoney(p.cost, currency)}</strong>
      </div>
      <div className="chart-tip-row">
        <span>Documents</span>
        <strong>{p.runs}</strong>
      </div>
    </div>
  );
}

export function CostChart({ data, currency = "USD" }: { data: ChartPoint[]; currency?: Currency }) {
  const total = data.reduce((s, d) => s + d.cost, 0);
  if (total <= 0) {
    return <p className="muted">No spend in this period.</p>;
  }
  return (
    <div className="chart cost-chart" role="img" aria-label="Daily LLM cost">
      <ResponsiveContainer width="100%" height={260}>
        <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} barCategoryGap="20%">
          <CartesianGrid vertical={false} />
          <XAxis
            dataKey="day"
            tickFormatter={shortDay}
            tickLine={false}
            axisLine={false}
            interval="preserveStartEnd"
            minTickGap={36}
            tickMargin={8}
          />
          <YAxis
            width={48}
            tickFormatter={(v: number) => axisCost(v, currency)}
            tickLine={false}
            axisLine={false}
            allowDecimals
            domain={[0, "auto"]}
            tickCount={4}
          />
          <Tooltip content={<Tip currency={currency} />} cursor={{ className: "chart-cursor" }} isAnimationActive={false} />
          <Bar dataKey="cost" className="cost-bar" radius={[4, 4, 0, 0]} maxBarSize={28} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
