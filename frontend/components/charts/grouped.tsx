"use client";
import { Bar, BarChart, CartesianGrid, ErrorBar, LabelList, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Spread } from "@/lib/inference";
import { axis, Hover, Legend, type Series } from "./frame";

export interface Group { group: string; values: Record<string, Spread | null> }

/** Medians as bars. The thin line shows the lowest and highest repeat. A missing value says so instead of being drawn as zero. */
export function Grouped({ label, groups, series, unit, format, limit, height = 240 }: {
  label: string; groups: Group[]; series: Series[]; unit: string; format: (value: number) => string; limit?: { value: number; label: string }; height?: number;
}) {
  const data = groups.map(({ group, values }) => ({ group, ...Object.fromEntries(series.flatMap(({ key }): [string, number | null | [number, number]][] => {
    const found = values[key];
    return found ? [[key, found.median], [`${key}-spread`, [found.median - found.low, found.high - found.median]]] : [[key, null]];
  })) }));
  const missing = groups.flatMap(({ group, values }) => series.filter(({ key }) => !values[key]).map(({ name }) => `${name}, ${group}`));
  return (
    <figure aria-label={label} className="min-w-0">
      <div className="mb-1 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1"><p className="text-xs text-faint">{unit}</p><Legend series={series} shape="box" /></div>
      <ResponsiveContainer width="100%" height={height} initialDimension={{ width: 480, height }}>
        <BarChart data={data} margin={{ top: 20, right: 8, bottom: 0, left: 0 }} barGap={2} barCategoryGap="28%" accessibilityLayer>
          <CartesianGrid vertical={false} stroke="var(--line)" />
          <XAxis dataKey="group" {...axis} interval={0} />
          <YAxis width={46} tickFormatter={(value: number) => (value === 0 ? "0" : format(value))} {...axis} axisLine={false} domain={[0, "auto"]} tickCount={5} />
          <Tooltip cursor={{ fill: "var(--sunken)", opacity: 0.6 }} isAnimationActive={false} content={({ active, label: at }) => {
            const group = groups.find((item) => item.group === at);
            return active && group ? <Hover title={at} rows={series.map(({ key, name, color }) => {
              const found = group.values[key];
              return { name, color, value: found ? `${format(found.median)} (${format(found.low)}–${format(found.high)})` : "not available" };
            })} /> : null;
          }} />
          {limit && <ReferenceLine y={limit.value} ifOverflow="extendDomain" stroke="var(--ink)" strokeDasharray="4 3" label={{ value: limit.label, position: "insideBottomLeft", fill: "var(--soft)", fontSize: 11 }} />}
          {series.map((item) => (
            <Bar key={item.key} dataKey={item.key} name={item.name} fill={item.color} radius={[3, 3, 0, 0]} minPointSize={1} maxBarSize={44} isAnimationActive={false}>
              <ErrorBar dataKey={`${item.key}-spread`} width={5} strokeWidth={1.25} stroke="var(--ink)" />
              <LabelList dataKey={item.key} content={({ x, y, width, height, value, index }) => {
                const found = groups[index ?? 0]?.values[item.key];
                if (!found || typeof value !== "number") return null;
                const above = found.median ? ((found.high - found.median) * Number(height)) / found.median : 0; // clear of the range line
                return <text x={Number(x) + Number(width) / 2} y={Number(y) - above - 6} textAnchor="middle" fill="var(--soft)" fontSize={11}>{value === 0 ? "0" : format(value)}</text>;
              }} />
            </Bar>
          ))}
        </BarChart>
      </ResponsiveContainer>
      {missing.length > 0 && <p className="mt-1 text-xs text-faint">Not available: {missing.join("; ")}. A p99 needs at least 200 requests.</p>}
    </figure>
  );
}
