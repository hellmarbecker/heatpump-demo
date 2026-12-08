import { useState } from 'react'
import { fmtBytes, fmtNum, query, type Params, type QueryStats } from '../ch'
import { QueryInfo } from '../components/QueryInfo'
import { source, type Schema } from '../source'
import { useQuery } from '../useQuery'

interface Storage { table: string; rows: number; compressed: number; uncompressed: number; parts: number; lo: number; hi: number }

const TIME = 'ts >= {from:DateTime} AND ts < {to:DateTime}'

const SCHEMAS: Schema[] = ['wide', 'narrow', 'map']
const LABEL: Record<string, string> = {
  telemetry: 'telemetry (wide)', telemetry_narrow: 'telemetry_narrow', telemetry_map_b: 'telemetry_map_b (map)',
}

/** The same question asked of every schema. Each builds its SQL via source(). */
const SCENARIOS: { key: string; title: string; note: string; build: (schema: Schema, p: Params) => string }[] = [
  {
    key: 'core',
    title: 'State filter + measurement, all pumps',
    note: 'avg(cop) per 15 min where compressor_on = 1 and defrost_active = 0, which is the core use case.',
    build: (s, p) => `SELECT toStartOfInterval(ts, INTERVAL 15 MINUTE) AS t, avg(cop) AS v
FROM ${source(s, ['cop', 'compressor_on', 'defrost_active'], TIME, p)}
WHERE ${TIME} AND compressor_on = 1 AND defrost_active = 0
GROUP BY t ORDER BY t`,
  },
  {
    key: 'pump',
    title: 'One pump, 8 variables',
    note: 'The pump detail page: temperatures, power and COP for pump #1.',
    build: (s, p) => {
      p.pump = 1
      const f = `pump_id = {pump:UInt32} AND ${TIME}`
      return `SELECT toStartOfInterval(ts, INTERVAL 15 MINUTE) AS t,
       avg(t_outdoor), avg(t_flow), avg(t_return), avg(t_dhw), avg(power_in), avg(heat_out), avgIf(cop, compressor_on = 1)
FROM ${source(s, ['t_outdoor', 't_flow', 't_return', 't_dhw', 'power_in', 'heat_out', 'cop', 'compressor_on'], f, p)}
WHERE ${f}
GROUP BY t ORDER BY t`
    },
  },
  {
    key: 'fleet',
    title: 'Fleet KPI by firmware (join)',
    note: 'Defrost share of run time by firmware, joined to the pumps table.',
    build: (s, p) => `SELECT p.firmware, 100 * sumIf(defrost_active, compressor_on = 1) / countIf(compressor_on = 1) AS v
FROM ${source(s, ['defrost_active', 'compressor_on'], TIME, p)} AS t
INNER JOIN heatpump.pumps AS p ON p.pump_id = t.pump_id
WHERE t.ts >= {from:DateTime} AND t.ts < {to:DateTime}
GROUP BY p.firmware ORDER BY p.firmware`,
  },
  {
    key: 'sparse',
    title: 'Sparse measurement + state filter',
    note: 'avg(m_sensor_0008) per 15 min where compressor_on = 1. The sensor channel is in ~5% of reports (model-specific, not sent every minute).',
    build: (s, p) => `SELECT toStartOfInterval(ts, INTERVAL 15 MINUTE) AS t, avg(m_sensor_0008) AS v
FROM ${source(s, ['m_sensor_0008', 'compressor_on'], TIME, p)}
WHERE ${TIME} AND compressor_on = 1
GROUP BY t ORDER BY t`,
  },
  {
    key: 'sparse1',
    title: 'One sparse variable, all pumps',
    note: 'avg(m_sensor_0008) per hour, no filter. Narrow reads only the rows that exist; wide reads the column plus its NULL map.',
    build: (s, p) => `SELECT toStartOfHour(ts) AS t, avg(m_sensor_0008) AS v
FROM ${source(s, ['m_sensor_0008'], TIME, p)}
WHERE ${TIME}
GROUP BY t ORDER BY t`,
  },
  {
    key: 'one',
    title: 'One variable, all pumps',
    note: 'avg(t_outdoor) per hour, with no state filter: a core variable, present in every report. No pivot needed.',
    build: (s, p) => `SELECT toStartOfHour(ts) AS t, avg(t_outdoor) AS v
FROM ${source(s, ['t_outdoor'], TIME, p)}
WHERE ${TIME}
GROUP BY t ORDER BY t`,
  },
]

type Result = { stats?: QueryStats; error?: string }

export function Schemas() {
  const storage = useQuery<Storage>(
    `SELECT table, sum(rows) AS rows, sum(data_compressed_bytes) AS compressed,
       sum(data_uncompressed_bytes) AS uncompressed, count() AS parts,
       toUnixTimestamp(min(min_time)) AS lo, toUnixTimestamp(max(max_time)) AS hi
FROM system.parts
WHERE database = 'heatpump' AND table IN ('telemetry', 'telemetry_narrow', 'telemetry_map_b') AND active
GROUP BY table ORDER BY table`, {})
  // Pump-minutes per table: op_mode is a core variable, so it is in every report.
  const minutes = useQuery<{ wide: number; narrow: number; map: number }>(
    `SELECT (SELECT count() FROM heatpump.telemetry) AS wide,
       (SELECT count() FROM heatpump.telemetry_narrow WHERE var = 'op_mode') AS narrow,
       (SELECT count() FROM heatpump.telemetry_map_b) AS map`, {})
  const [results, setResults] = useState<Record<string, Record<Schema, Result>>>({})
  const [running, setRunning] = useState(false)

  // Benchmark window: the last 24 h that all tables cover. Only the map table is streamed now,
  // so the window ends where wide and narrow stopped.
  const all = storage.data.length === SCHEMAS.length
  const to = all ? Math.min(...storage.data.map((r) => r.hi)) + 1 : 0
  const from = all ? Math.max(to - 86400, ...storage.data.map((r) => r.lo)) : 0

  async function run() {
    setRunning(true)
    setResults({})
    for (const sc of SCENARIOS) {
      for (const schema of SCHEMAS) {
        const p: Params = { from, to }
        const sql = sc.build(schema, p)
        let r: Result
        try { r = { stats: (await query(sql, p)).statistics } } catch (e) { r = { error: String((e as Error).message) } }
        setResults((prev) => ({ ...prev, [sc.key]: { ...prev[sc.key], [schema]: r } }))
      }
    }
    setRunning(false)
  }

  return (
    <>
      <div className="card" style={{ marginBottom: 16 }}>
        <h2>Storage</h2>
        <p className="sub">The same simulated data in three layouts. Each pump-minute is 1 wide row (with 1,800 columns, mostly NULL),
          one narrow row per value the pump actually reported, or 1 map row (38 core columns plus a map of the sparse values).</p>
        <table className="data">
          <thead><tr>
            <th>Table</th><th className="num">Rows</th><th className="num">Pump-minutes</th><th className="num">Compressed</th>
            <th className="num">Uncompressed</th><th className="num">Ratio</th><th className="num">Bytes / pump-minute</th><th className="num">Values / pump-minute</th><th className="num">Parts</th>
          </tr></thead>
          <tbody>
            {storage.data.map((r) => {
              const m = minutes.data[0]
              const pm = (r.table === 'telemetry' ? m?.wide : r.table === 'telemetry_narrow' ? m?.narrow : m?.map) ?? NaN
              const perMinute = r.table === 'telemetry_narrow' ? r.rows / pm : NaN
              return (
                <tr key={r.table}>
                  <td>{LABEL[r.table] ?? r.table}</td>
                  <td className="num">{fmtNum(r.rows)}</td>
                  <td className="num">{fmtNum(pm)}</td>
                  <td className="num">{fmtBytes(r.compressed)}</td>
                  <td className="num">{fmtBytes(r.uncompressed)}</td>
                  <td className="num">{fmtNum(r.uncompressed / r.compressed, 1)}×</td>
                  <td className="num">{fmtNum(r.compressed / pm)}</td>
                  <td className="num">{r.table === 'telemetry' ? '1,800 columns' : r.table === 'telemetry_narrow' ? `${fmtNum(perMinute)} (${fmtNum(100 * perMinute / 1800, 1)} %)` : '38 columns + map keys'}</td>
                  <td className="num">{fmtNum(r.parts)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
        <p className="sub" style={{ marginTop: 8 }}>
          Narrow row counts include rows hidden by lightweight deletes until the next merge. While <code>hpgen derive-narrow</code> is
          running, the narrow table covers less time than the wide one. Only <code>telemetry_map_b</code> is streamed
          (<code>hpgen stream --schema map</code>); wide and narrow end where the stream was switched.
        </p>
        <QueryInfo result={storage.result} />
      </div>

      <div className="card">
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <div>
            <h2>Same question, three schemas</h2>
            <p className="sub">
              {from ? `Window: ${new Date(from * 1000).toLocaleString()} – ${new Date(to * 1000).toLocaleString()} (last 24 h covered by all tables). ` : ''}
              Queries run one at a time; numbers are from ClickHouse's own statistics.
            </p>
          </div>
          <button className="btn primary" disabled={running || !from} onClick={run}>{running ? 'Running…' : 'Run comparison'}</button>
        </div>
        <table className="data">
          <thead><tr>
            <th>Scenario</th><th>Schema</th><th className="num">Time</th><th className="num">Rows read</th>
            <th className="num">Bytes read</th><th className="num">Peak memory</th>
          </tr></thead>
          <tbody>
            {SCENARIOS.map((sc) => SCHEMAS.map((schema, i) => {
              const r = results[sc.key]?.[schema]
              const w = results[sc.key]?.wide?.stats
              const ratio = (a?: number, b?: number) => (schema !== 'wide' && a != null && b ? ` (${fmtNum(a / b, 1)}×)` : '')
              return (
                <tr key={sc.key + schema}>
                  {i === 0 && <td rowSpan={SCHEMAS.length} style={{ maxWidth: 360 }}><b>{sc.title}</b><div className="muted">{sc.note}</div></td>}
                  <td>{schema}</td>
                  {r?.error ? <td colSpan={4} className="error">{r.error.slice(0, 160)}</td> : r?.stats ? (
                    <>
                      <td className="num">{fmtNum(r.stats.elapsed * 1000)} ms{ratio(r.stats.elapsed, w?.elapsed)}</td>
                      <td className="num">{fmtNum(r.stats.rows_read)}{ratio(r.stats.rows_read, w?.rows_read)}</td>
                      <td className="num">{fmtBytes(r.stats.bytes_read)}{ratio(r.stats.bytes_read, w?.bytes_read)}</td>
                      <td className="num">{r.stats.memory_usage != null ? fmtBytes(r.stats.memory_usage) : '–'}{ratio(r.stats.memory_usage, w?.memory_usage)}</td>
                    </>
                  ) : <td colSpan={4} className="muted">{running ? '…' : '–'}</td>}
                </tr>
              )
            }))}
          </tbody>
        </table>
      </div>
    </>
  )
}
