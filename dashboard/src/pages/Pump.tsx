import { useEffect, useState } from 'react'
import { fmtNum } from '../ch'
import { TimeChart } from '../components/charts'
import { RangePicker } from '../components/Controls'
import { QueryInfo } from '../components/QueryInfo'
import { label, rangeParams, type Meta, type RangeKey } from '../meta'
import { source, type Schema } from '../source'
import { useQuery } from '../useQuery'

// op_mode identity colors: categorical slots in fixed order; standby is neutral.
const MODE_COLOR: Record<number, string> = {
  0: 'var(--neutral)', 1: 'var(--series-1)', 2: 'var(--series-2)', 3: 'var(--series-3)',
}

const SERIES_VARS = ['t_outdoor', 't_flow', 't_return', 't_dhw', 'power_in', 'heat_out', 'cop', 'compressor_on', 'op_mode', 'defrost_active', 'error_code']
const COUNTER_VARS = ['energy_in_wh', 'heat_out_wh', 'compressor_starts', 'compressor_run_min', 'defrost_count']
const PUMP_TIME = 'pump_id = {pump:UInt32} AND ts >= {from:DateTime} AND ts < {to:DateTime}'

export function Pump({ meta, schema, pumpId, onChangePump }: { meta: Meta; schema: Schema; pumpId: number; onChangePump: (id: number) => void }) {
  const [range, setRange] = useState<RangeKey>('24h')
  const [text, setText] = useState(String(pumpId))
  useEffect(() => setText(String(pumpId)), [pumpId])
  const p = { ...rangeParams(meta, range), pump: pumpId }
  const pSeries = { ...p }, pCounters = { ...p }

  const info = useQuery<{ serial: string; model: string; rated_kw: number; source: string; firmware: string; country: string; install_date: string }>(
    `SELECT serial, model, rated_kw, source, firmware, country, install_date FROM heatpump.pumps FINAL WHERE pump_id = {pump:UInt32}`, p)

  const series = useQuery<Record<string, number>>(
    `SELECT toUnixTimestamp(toStartOfInterval(ts, toIntervalSecond({bucket:UInt32}))) AS t,
       avg(t_outdoor) AS t_outdoor, avg(t_flow) AS t_flow, avg(t_return) AS t_return, avg(t_dhw) AS t_dhw,
       avg(power_in) AS power_in, avg(heat_out) AS heat_out,
       avgIf(cop, compressor_on = 1) AS cop,
       topK(1)(op_mode)[1] AS op_mode,
       max(defrost_active) AS defrost, max(error_code) AS error_code
FROM ${source(schema, SERIES_VARS, PUMP_TIME, pSeries)}
WHERE ${PUMP_TIME}
GROUP BY t ORDER BY t`, pSeries)

  const counters = useQuery<{ energy_kwh: number; heat_kwh: number; starts: number; run_h: number; defrosts: number }>(
    `SELECT (max(energy_in_wh) - min(energy_in_wh)) / 1000 AS energy_kwh,
       (max(heat_out_wh) - min(heat_out_wh)) / 1000 AS heat_kwh,
       max(compressor_starts) - min(compressor_starts) AS starts,
       (max(compressor_run_min) - min(compressor_run_min)) / 60 AS run_h,
       max(defrost_count) - min(defrost_count) AS defrosts
FROM ${source(schema, COUNTER_VARS, PUMP_TIME, pCounters)}
WHERE ${PUMP_TIME}`, pCounters)

  const i = info.data[0]
  const c = counters.data[0]
  const modeVar = meta.byName.get('op_mode')
  const go = () => { const n = Number(text); if (Number.isInteger(n) && n > 0) onChangePump(n) }

  return (
    <>
      <div className="filters">
        <label className="field">Pump ID
          <input value={text} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && go()} onBlur={go} style={{ width: 100 }} />
        </label>
        <RangePicker value={range} onChange={setRange} />
      </div>
      {i ? (
        <div className="tiles">
          <div className="card tile"><div className="value">#{pumpId}</div><div className="label">{i.serial} · {i.model} ({i.rated_kw} kW, {i.source} source)</div></div>
          <div className="card tile"><div className="value">{i.firmware}</div><div className="label">Firmware · {i.country} · installed {i.install_date}</div></div>
          <div className="card tile"><div className="value">{c ? fmtNum(c.energy_kwh, 1) : '–'} kWh</div><div className="label">Electricity in range</div></div>
          <div className="card tile"><div className="value">{c && c.energy_kwh ? fmtNum(c.heat_kwh / c.energy_kwh, 2) : '–'}</div><div className="label">Seasonal performance (heat ÷ electricity)</div></div>
          <div className="card tile"><div className="value">{c ? `${fmtNum(c.starts)} / ${fmtNum(c.defrosts)}` : '–'}</div><div className="label">Compressor starts / defrosts</div></div>
        </div>
      ) : <p className="muted">Pump #{pumpId} not found.</p>}

      <div className="card" style={{ marginBottom: 16 }}>
        <h2>Operating mode</h2>
        <div className="legend">
          {[0, 1, 2, 3].map((m) => <span key={m}><i className="box" style={{ background: MODE_COLOR[m] }} />{label(modeVar, m)}</span>)}
        </div>
        <div className="strip">
          {series.data.map((r) => (
            <div key={r.t} style={{ background: MODE_COLOR[r.op_mode] }}
              title={`${new Date(r.t * 1000).toLocaleString()}: ${label(modeVar, r.op_mode)}${r.defrost ? ' (defrost)' : ''}${r.error_code ? ` · error ${r.error_code}` : ''}`} />
          ))}
        </div>
      </div>

      <div className="grid cols-2">
        <div className="card">
          <h2>Temperatures (°C)</h2>
          <TimeChart data={series.data} digits={1} series={[
            { key: 't_outdoor', label: 'Outdoor' }, { key: 't_flow', label: 'Flow' },
            { key: 't_return', label: 'Return' }, { key: 't_dhw', label: 'Hot water tank' },
          ]} />
        </div>
        <div className="card">
          <h2>Power (kW)</h2>
          <TimeChart data={series.data} digits={2} series={[
            { key: 'power_in', label: 'Electrical input' }, { key: 'heat_out', label: 'Heat output' },
          ]} />
        </div>
        <div className="card">
          <h2>COP while running</h2>
          <TimeChart data={series.data} digits={2} series={[{ key: 'cop', label: 'COP' }]} />
          <QueryInfo result={series.result} />
        </div>
      </div>
    </>
  )
}
