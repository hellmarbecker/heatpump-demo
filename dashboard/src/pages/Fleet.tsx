import { useState } from 'react'
import { fmtNum } from '../ch'
import { BarsChart, TimeChart } from '../components/charts'
import { RangePicker } from '../components/Controls'
import { QueryInfo } from '../components/QueryInfo'
import { label, rangeParams, type Meta, type RangeKey } from '../meta'
import { PUMP_ATTRS } from '../sql'
import { source, type Schema } from '../source'
import { useQuery } from '../useQuery'

const COMPARE = {
  cop: { label: 'Heating COP', digits: 2, sql: 'avgIf(cop, op_mode = 1 AND defrost_active = 0)', vars: ['cop', 'op_mode', 'defrost_active'] },
  defrost: { label: 'Defrost share of run time (%)', digits: 2, sql: '100 * sumIf(defrost_active, compressor_on = 1) / countIf(compressor_on = 1)', vars: ['defrost_active', 'compressor_on'] },
  alarm: { label: 'Time in alarm (%)', digits: 3, sql: '100 * avg(alarm_active)', vars: ['alarm_active'] },
  p_low: { label: 'Low-side pressure while running (bar)', digits: 2, sql: 'avgIf(p_low, compressor_on = 1)', vars: ['p_low', 'compressor_on'] },
} as const
type CompareKey = keyof typeof COMPARE

export function Fleet({ meta, schema, onOpenPump }: { meta: Meta; schema: Schema; onOpenPump: (id: number) => void }) {
  const [range, setRange] = useState<RangeKey>('24h')
  const [dim, setDim] = useState<(typeof PUMP_ATTRS)[number]>('firmware')
  const [metric, setMetric] = useState<CompareKey>('defrost')
  const rp = rangeParams(meta, range)
  const now = { from: meta.maxTs - 600, to: meta.maxTs + 1 }
  const TIME = 'ts >= {from:DateTime} AND ts < {to:DateTime}'
  // each query gets its own params object: source() adds the narrow variable list to it
  const pTiles = { ...now }, pLoad = { ...rp }, pCompare = { ...rp }, pAlarms = { ...now }

  const tiles = useQuery<{ pumps: number; running: number; cop: number; power_kw: number; alarms: number }>(
    `SELECT uniq(pump_id) AS pumps,
       100 * avg(compressor_on) AS running,
       avgIf(cop, op_mode = 1 AND defrost_active = 0) AS cop,
       sum(power_in) / 10 AS power_kw,
       uniqIf(pump_id, alarm_active = 1) AS alarms
FROM ${source(schema, ['compressor_on', 'cop', 'op_mode', 'defrost_active', 'power_in', 'alarm_active'], TIME, pTiles)}
WHERE ts >= {from:DateTime} AND ts < {to:DateTime}`, pTiles)

  const load = useQuery<Record<string, number>>(
    `SELECT toUnixTimestamp(toStartOfInterval(ts, toIntervalSecond({bucket:UInt32}))) AS t,
       avg(power_in) * uniq(pump_id) AS power,
       avg(heat_out) * uniq(pump_id) AS heat
FROM ${source(schema, ['power_in', 'heat_out'], TIME, pLoad)}
WHERE ts >= {from:DateTime} AND ts < {to:DateTime}
GROUP BY t ORDER BY t`, pLoad)

  const compare = useQuery<{ v: string; value: number; samples: number }>(
    `SELECT p.${dim} AS v, ${COMPARE[metric].sql} AS value, count() AS samples
FROM ${source(schema, [...COMPARE[metric].vars], TIME, pCompare)} AS t
INNER JOIN heatpump.pumps AS p ON p.pump_id = t.pump_id
WHERE t.ts >= {from:DateTime} AND t.ts < {to:DateTime}
GROUP BY v ORDER BY v`, pCompare)

  const alarms = useQuery<{ pump_id: number; error_code: number; since: number; model: string; country: string; firmware: string }>(
    `SELECT a.pump_id AS pump_id, a.error_code AS error_code, s.since AS since,
       p.model AS model, p.country AS country, p.firmware AS firmware
FROM (
  SELECT pump_id, argMax(error_code, ts) AS error_code, max(ts) AS last
  FROM ${source(schema, ['error_code'], TIME, pAlarms)}
  WHERE ts >= {from:DateTime} AND ts < {to:DateTime}
  GROUP BY pump_id HAVING error_code != 0
) AS a
LEFT JOIN (
  SELECT pump_id, toUnixTimestamp(min(ts)) AS since
  FROM ${source(schema, ['error_code'], 'ts >= {from:DateTime} - INTERVAL 1 DAY', pAlarms)}
  WHERE ts >= {from:DateTime} - INTERVAL 1 DAY AND error_code != 0 GROUP BY pump_id
) AS s USING pump_id
LEFT JOIN heatpump.pumps AS p USING pump_id
ORDER BY a.error_code, a.pump_id LIMIT 50`, pAlarms)

  const t = tiles.data[0]
  const errVar = meta.byName.get('error_code')
  return (
    <>
      <div className="tiles">
        <Tile label="Pumps reporting (last 10 min)" value={t ? fmtNum(t.pumps) : '–'} />
        <Tile label="Compressors running" value={t ? `${fmtNum(t.running, 1)} %` : '–'} />
        <Tile label="Avg heating COP" value={t ? fmtNum(t.cop, 2) : '–'} />
        <Tile label="Fleet electrical load" value={t ? `${fmtNum(t.power_kw / 1000, 2)} MW` : '–'} />
        <Tile label="Pumps in alarm" value={t ? fmtNum(t.alarms) : '–'} />
      </div>
      <div className="filters"><RangePicker value={range} onChange={setRange} /></div>

      <div className="card" style={{ marginBottom: 16 }}>
        <h2>Fleet electrical load vs. heat delivered (kW)</h2>
        <p className="sub">Average per pump × pumps reporting, per bucket.</p>
        <TimeChart data={load.data} digits={0}
          series={[{ key: 'power', label: 'Electrical input (kW)' }, { key: 'heat', label: 'Heat output (kW)' }]} />
        <QueryInfo result={load.result} />
      </div>

      <div className="grid cols-2">
        <div className="card">
          <div className="row" style={{ justifyContent: 'space-between', alignItems: 'flex-end' }}>
            <h2>{COMPARE[metric].label}</h2>
            <div className="row">
              <label className="field">Metric
                <select value={metric} onChange={(e) => setMetric(e.target.value as CompareKey)}>
                  {Object.entries(COMPARE).map(([k, c]) => <option key={k} value={k}>{c.label}</option>)}
                </select>
              </label>
              <label className="field">by
                <select value={dim} onChange={(e) => setDim(e.target.value as typeof dim)}>
                  {PUMP_ATTRS.map((a) => <option key={a}>{a}</option>)}
                </select>
              </label>
            </div>
          </div>
          {compare.error ? <p className="error">{compare.error}</p> :
            <BarsChart data={compare.data} xKey="v" yKey="value" yLabel={COMPARE[metric].label} digits={COMPARE[metric].digits} />}
          <QueryInfo result={compare.result} />
        </div>
        <div className="card">
          <h2>Active alarms</h2>
          <p className="sub">Pumps whose latest report in the last 10 minutes carries an error code.</p>
          {alarms.error ? <p className="error">{alarms.error}</p> : alarms.data.length === 0 ? <p className="muted">No active alarms.</p> : (
            <table className="data">
              <thead><tr><th>Pump</th><th>Error</th><th>First error (24 h)</th><th>Model</th><th>Firmware</th><th>Country</th></tr></thead>
              <tbody>
                {alarms.data.map((a) => (
                  <tr key={a.pump_id}>
                    <td><button className="link" onClick={() => onOpenPump(a.pump_id)}>#{a.pump_id}</button></td>
                    <td><span className="status">{a.error_code} · {label(errVar, a.error_code)}</span></td>
                    <td>{a.since ? new Date(a.since * 1000).toLocaleString() : '–'}</td>
                    <td>{a.model}</td><td>{a.firmware}</td><td>{a.country}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <QueryInfo result={alarms.result} />
        </div>
      </div>
    </>
  )
}

function Tile({ label, value }: { label: string; value: string }) {
  return <div className="card tile"><div className="value">{value}</div><div className="label">{label}</div></div>
}
