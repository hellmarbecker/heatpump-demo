import {
  Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { fmtNum } from '../ch'

// Categorical slots in fixed order (validated default palette); never cycled.
export const SERIES = ['var(--series-1)', 'var(--series-2)', 'var(--series-3)', 'var(--series-4)']

export interface SeriesDef { key: string; label: string }

const axis = { stroke: 'var(--text-secondary)', fontSize: 11, tickLine: false, axisLine: false } as const

const fmtTime = (spanSeconds: number) => (t: number) => {
  const d = new Date(t * 1000)
  return spanSeconds > 2 * 86400
    ? d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) + ' ' + d.toLocaleTimeString(undefined, { hour: '2-digit' })
    : d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
}

export function Legend({ series }: { series: SeriesDef[] }) {
  if (series.length < 2) return null
  return (
    <div className="legend">
      {series.map((s, i) => (
        <span key={s.key}><i style={{ background: SERIES[i] }} />{s.label}</span>
      ))}
    </div>
  )
}

export function TimeChart({ data, series, height = 280, digits = 2 }: {
  data: Record<string, number>[]; series: SeriesDef[]; height?: number; digits?: number
}) {
  if (!data.length) return <p className="muted">No rows match.</p>
  const span = data[data.length - 1].t - data[0].t
  return (
    <>
      <Legend series={series} />
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="var(--grid)" vertical={false} />
          <XAxis dataKey="t" type="number" domain={['dataMin', 'dataMax']} tickFormatter={fmtTime(span)} {...axis} minTickGap={40} />
          <YAxis {...axis} width={56} tickFormatter={(v) => fmtNum(v, Math.abs(v) < 10 ? 1 : 0)} />
          <Tooltip
            cursor={{ stroke: 'var(--text-secondary)', strokeDasharray: '3 3' }}
            content={({ active, payload, label }) =>
              active && payload?.length ? (
                <div className="tooltip">
                  <div className="t">{new Date(Number(label) * 1000).toLocaleString()}</div>
                  {payload.map((p) => (
                    <div key={String(p.dataKey)}>
                      <span style={{ color: String(p.color) }}>━ </span>
                      {series.find((s) => s.key === p.dataKey)?.label}: <b>{fmtNum(Number(p.value), digits)}</b>
                    </div>
                  ))}
                </div>
              ) : null
            }
          />
          {series.map((s, i) => (
            <Line key={s.key} dataKey={s.key} stroke={SERIES[i]} strokeWidth={2} dot={false}
              activeDot={{ r: 4, stroke: 'var(--surface-1)', strokeWidth: 2 }} isAnimationActive={false} connectNulls />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </>
  )
}

export function BarsChart({ data, xKey, yKey, yLabel, height = 260, digits = 2 }: {
  data: Record<string, string | number>[]; xKey: string; yKey: string; yLabel: string; height?: number; digits?: number
}) {
  if (!data.length) return <p className="muted">No rows match.</p>
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={data} margin={{ top: 16, right: 16, bottom: 0, left: 0 }} barCategoryGap={2}>
        <CartesianGrid stroke="var(--grid)" vertical={false} />
        <XAxis dataKey={xKey} {...axis} interval={0} />
        <YAxis {...axis} width={56} tickFormatter={(v) => fmtNum(v, Math.abs(v) < 10 ? 1 : 0)} />
        <Tooltip
          cursor={{ fill: 'var(--grid)' }}
          content={({ active, payload, label }) =>
            active && payload?.length ? (
              <div className="tooltip">
                <div className="t">{label}</div>
                {yLabel}: <b>{fmtNum(Number(payload[0].value), digits)}</b>
                {payload[0].payload.samples != null && (
                  <div className="muted">{fmtNum(Number(payload[0].payload.samples))} samples</div>
                )}
              </div>
            ) : null
          }
        />
        <Bar dataKey={yKey} fill="var(--series-1)" radius={[4, 4, 0, 0]} maxBarSize={48} isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer>
  )
}
