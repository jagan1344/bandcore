"use client";

/**
 * Chart wrappers. Rules (dataviz method): one y-axis only, 2px lines, >=8px markers,
 * recessive grid, legend whenever >= 2 series, hover tooltip on every chart, and a
 * table view so no value is encoded by colour alone.
 */
import { ReactNode, useState } from "react";
import {
  Bar, BarChart, CartesianGrid, Cell, Line, LineChart, ReferenceLine, ResponsiveContainer, Scatter, ScatterChart,
  Tooltip, XAxis, YAxis, ZAxis,
} from "recharts";

export const SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
export const NEG = "#dc3c3d";
export const POS = "#257de0";
const AXIS = { stroke: "#cfd4db", tick: { fill: "#5c6470", fontSize: 11 }, tickLine: false } as const;

export type Pt = { x: number; y: number | null; label?: string; [k: string]: unknown };
export type Series = { key: string; name: string; color: string; points: Pt[]; dashed?: boolean; dots?: boolean; line?: boolean };

type Fmt = (v: number) => string;
const id: Fmt = (v) => String(v);

function Legend({ series }: { series: Series[] }) {
  if (series.length < 2) return null;
  return (
    <div className="legend" style={{ marginBottom: 8 }}>
      {series.map((s) => (
        <span key={s.key}>
          <span className={`sw ${s.line === false ? "dot" : s.dashed ? "dash" : ""}`}
                style={s.dashed ? { borderColor: s.color } : { background: s.color }} />
          {s.name}
        </span>
      ))}
    </div>
  );
}

function Tip({ active, payload, xFmt, yFmt, xName }: any) {
  if (!active || !payload?.length) return null;
  const x = payload[0]?.payload?.x;
  const lbl = payload[0]?.payload?.label;
  return (
    <div className="chart-tip">
      <div className="h">{lbl ?? `${xName ? xName + " " : ""}${xFmt(x)}`}</div>
      {payload.filter((p: any) => p.dataKey !== "x" && p.value !== null && p.value !== undefined).map((p: any, i: number) => (
        <div className="r" key={i}>
          <span><span style={{ display: "inline-block", width: 8, height: 8, borderRadius: 2, background: p.color ?? p.payload?.fill, marginRight: 6 }} />{p.name}</span>
          <strong>{yFmt(p.value)}</strong>
        </div>
      ))}
    </div>
  );
}

export function ChartFrame({ series, children, table, xName, yName, xFmt = id, yFmt = id }: {
  series: Series[]; children: ReactNode; table?: ReactNode; xName: string; yName: string; xFmt?: Fmt; yFmt?: Fmt;
}) {
  const [mode, setMode] = useState<"chart" | "table">("chart");
  return (
    <div>
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 4 }}>
        <Legend series={series} />
        <div className="seg" style={{ marginLeft: "auto" }}>
          <button className={mode === "chart" ? "on" : ""} onClick={() => setMode("chart")} type="button">Chart</button>
          <button className={mode === "table" ? "on" : ""} onClick={() => setMode("table")} type="button">Table</button>
        </div>
      </div>
      {mode === "chart" ? children : (table ?? <SeriesTable series={series} xName={xName} yName={yName} xFmt={xFmt} yFmt={yFmt} />)}
    </div>
  );
}

function SeriesTable({ series, xName, yName, xFmt, yFmt }: { series: Series[]; xName: string; yName: string; xFmt: Fmt; yFmt: Fmt }) {
  return (
    <div className="table-wrap scroll-y" style={{ maxHeight: 320 }}>
      <table className="t">
        <thead><tr><th>Series</th><th>{xName}</th><th className="right">{yName}</th></tr></thead>
        <tbody>
          {series.flatMap((s) => s.points.filter((p) => p.y !== null).map((p, i) => (
            <tr key={`${s.key}-${i}`}><td>{s.name}</td><td className="num">{p.label ?? xFmt(p.x)}</td><td className="right num">{yFmt(p.y as number)}</td></tr>
          )))}
        </tbody>
      </table>
    </div>
  );
}

export function LineChartX({ series, height = 300, xName, yName, xFmt = id, yFmt = id, xTicks, xDomain, yDomain, refY, table, xType = "number" }: {
  series: Series[]; height?: number; xName: string; yName: string; xFmt?: Fmt; yFmt?: Fmt; xTicks?: number[];
  xDomain?: [number | string, number | string]; yDomain?: [number | string, number | string]; refY?: number; table?: ReactNode; xType?: "number";
}) {
  return (
    <ChartFrame series={series} table={table} xName={xName} yName={yName} xFmt={xFmt} yFmt={yFmt}>
      <ResponsiveContainer width="100%" height={height}>
        <LineChart margin={{ top: 8, right: 16, bottom: 4, left: 4 }}>
          <CartesianGrid stroke="#eceef1" vertical={false} />
          <XAxis dataKey="x" type={xType} domain={xDomain ?? ["dataMin", "dataMax"]} ticks={xTicks} tickFormatter={xFmt} {...AXIS}
                 allowDuplicatedCategory={false} />
          <YAxis tickFormatter={yFmt} domain={yDomain ?? ["auto", "auto"]} width={62} {...AXIS} axisLine={false} />
          {refY !== undefined && <ReferenceLine y={refY} stroke="#868d97" strokeWidth={1} />}
          <Tooltip content={<Tip xFmt={xFmt} yFmt={yFmt} xName={xName} />} cursor={{ stroke: "#9aa1ab", strokeDasharray: "3 3" }} />
          {series.map((s) => (
            <Line key={s.key} data={s.points} dataKey="y" name={s.name} stroke={s.line === false ? "none" : s.color} strokeWidth={2}
                  strokeDasharray={s.dashed ? "5 4" : undefined} isAnimationActive={false} connectNulls
                  dot={s.dots || s.line === false ? { r: 4, fill: s.color, stroke: "#fff", strokeWidth: 2 } : false}
                  activeDot={{ r: 5, stroke: "#fff", strokeWidth: 2, fill: s.color }} />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}

export function ScatterX({ series, height = 300, xName, yName, xFmt = id, yFmt = id, refY, table }: {
  series: Series[]; height?: number; xName: string; yName: string; xFmt?: Fmt; yFmt?: Fmt; refY?: number; table?: ReactNode;
}) {
  return (
    <ChartFrame series={series.map((s) => ({ ...s, line: false }))} table={table} xName={xName} yName={yName} xFmt={xFmt} yFmt={yFmt}>
      <ResponsiveContainer width="100%" height={height}>
        <ScatterChart margin={{ top: 8, right: 16, bottom: 4, left: 4 }}>
          <CartesianGrid stroke="#eceef1" vertical={false} />
          <XAxis dataKey="x" type="number" name={xName} tickFormatter={xFmt} domain={["auto", "auto"]} {...AXIS} />
          <YAxis dataKey="y" type="number" name={yName} tickFormatter={yFmt} width={62} {...AXIS} axisLine={false} />
          <ZAxis range={[64, 64]} />
          {refY !== undefined && <ReferenceLine y={refY} stroke="#868d97" strokeWidth={1} />}
          <Tooltip content={<Tip xFmt={xFmt} yFmt={yFmt} xName={xName} />} cursor={{ strokeDasharray: "3 3" }} />
          {series.map((s) => (
            <Scatter key={s.key} name={s.name} data={s.points} fill={s.color} stroke="#fff" strokeWidth={1.5} isAnimationActive={false} />
          ))}
        </ScatterChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}

export type BarDatum = { label: string; value: number; color?: string };

/** Single-measure bars. signed=true colours by sign (diverging pair) and draws a zero baseline. */
export function BarsX({ data, height = 260, name, yFmt = id, signed = false, color = SERIES[0], xName = "" }: {
  data: BarDatum[]; height?: number; name: string; yFmt?: Fmt; signed?: boolean; color?: string; xName?: string;
}) {
  const series: Series[] = [{ key: "v", name, color, points: data.map((d, i) => ({ x: i, y: d.value, label: d.label })) }];
  // rotate tick labels when they would not fit side by side
  const rotate = data.length > 10 || data.reduce((n, d) => n + d.label.length, 0) > 70;
  return (
    <ChartFrame series={series} xName={xName || "Item"} yName={name} yFmt={yFmt}>
      <ResponsiveContainer width="100%" height={height}>
        <BarChart data={data} margin={{ top: 8, right: 16, bottom: 4, left: 4 }} barCategoryGap="22%">
          <CartesianGrid stroke="#eceef1" vertical={false} />
          <XAxis dataKey="label" {...AXIS} interval={0} angle={rotate ? -30 : 0} textAnchor={rotate ? "end" : "middle"}
                 height={rotate ? 64 : 28} />
          <YAxis tickFormatter={yFmt} width={62} {...AXIS} axisLine={false} />
          {signed && <ReferenceLine y={0} stroke="#868d97" />}
          <Tooltip content={<BarTip name={name} yFmt={yFmt} />} cursor={{ fill: "rgba(0,0,0,0.04)" }} />
          <Bar dataKey="value" name={name} radius={[4, 4, 0, 0]} isAnimationActive={false} maxBarSize={44}>
            {data.map((d, i) => <Cell key={i} fill={d.color ?? (signed ? (d.value < 0 ? NEG : POS) : color)} />)}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}

function BarTip({ active, payload, name, yFmt }: any) {
  if (!active || !payload?.length) return null;
  const d = payload[0].payload;
  return <div className="chart-tip"><div className="h">{d.label}</div><div className="r"><span>{name}</span><strong>{yFmt(d.value)}</strong></div></div>;
}
