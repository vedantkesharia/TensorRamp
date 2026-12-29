"use client";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { axis, Hover, Legend, type Series } from "./frame";

export type Point = Record<string, number | null>;

export function Lines({ label, data, series, x = "step", unit, format, marks = [], height = 260, fitted = false }: {
  label: string; data: Point[]; series: Series[]; x?: string; unit: string; format: (value: number) => string; marks?: { x: number; label: string }[]; height?: number; fitted?: boolean;
}) {
  const dots = data.length <= 16;
  return (
    <figure aria-label={label}>
      <div className="mb-1 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1"><p className="text-xs text-faint">{unit}</p><Legend series={series} /></div>
      <ResponsiveContainer width="100%" height={height} initialDimension={{ width: 600, height }}>
        <LineChart data={data} margin={{ top: marks.length ? 18 : 8, right: 12, bottom: 16, left: 0 }} accessibilityLayer>
          <CartesianGrid vertical={false} stroke="var(--line)" />
          <XAxis dataKey={x} type="number" domain={["dataMin", "dataMax"]} allowDecimals={false} tickCount={dots ? data.length : 7} {...axis}
            label={{ value: "Optimizer step", position: "insideBottom", offset: -10, fill: "var(--faint)", fontSize: 11 }} />
          <YAxis width={44} tickFormatter={(value: number) => (value === 0 ? "0" : format(value))} domain={fitted ? ["auto", "auto"] : [0, "auto"]} {...axis} axisLine={false} />
          {marks.map((mark) => <ReferenceLine key={mark.x} x={mark.x} stroke="var(--faint)" strokeDasharray="3 3" label={{ value: mark.label, position: "top", fill: "var(--soft)", fontSize: 11 }} />)}
          <Tooltip cursor={{ stroke: "var(--line-strong)" }} isAnimationActive={false} content={({ active, payload, label: at }) => active && payload?.length ? (
            <Hover title={`Step ${at}`} rows={payload.map((row) => ({ name: String(row.name), value: format(Number(row.value)), color: row.color }))} />) : null} />
          {series.map((item) => (
            <Line key={item.key} dataKey={item.key} name={item.name} stroke={item.color} strokeWidth={item.width ?? 2} strokeDasharray={item.dash} isAnimationActive={false} connectNulls={false}
              dot={dots ? { r: 3, fill: item.color, stroke: "var(--surface)", strokeWidth: 1.5, strokeDasharray: "none" } : false} activeDot={{ r: 4.5, stroke: "var(--surface)", strokeWidth: 2 }} />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </figure>
  );
}
