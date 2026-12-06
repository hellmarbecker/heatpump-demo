import { useMemo, useState } from 'react'
import type { Params } from '../ch'
import { fmtNum } from '../ch'
import { BarsChart, TimeChart } from '../components/charts'
import { PumpPicker, RangePicker, VariablePicker } from '../components/Controls'
import { QueryInfo } from '../components/QueryInfo'
import { label, rangeParams, unitSuffix, type Meta, type RangeKey } from '../meta'
import { AGGS, ALL_PUMPS, PUMP_ATTRS, pumpClause, stateClauses, type AggKey, type PumpSelection, type StateCondition } from '../sql'
import { source, type Schema } from '../source'
import { useQuery } from '../useQuery'

/**
 * The core use case: filter rows by one or more STATE columns, then aggregate
 * one or more MEASUREMENT columns over one pump or a set of pumps.
 */
export function Explorer({ meta, schema, onOpenPump }: { meta: Meta; schema: Schema; onOpenPump: (id: number) => void }) {
  const [range, setRange] = useState<RangeKey>('24h')
  const [pumps, setPumps] = useState<PumpSelection>(ALL_PUMPS)
  const [conds, setConds] = useState<StateCondition[]>([
    { column: 'compressor_on', values: [1] },
    { column: 'defrost_active', values: [0] },
  ])
  const [measures, setMeasures] = useState<string[]>(['cop'])
  const [agg, setAgg] = useState<AggKey>('avg')
  const [groupBy, setGroupBy] = useState<string>('op_mode')
  const [dir, setDir] = useState<'ASC' | 'DESC'>('ASC')

  const isAttr = (PUMP_ATTRS as readonly string[]).includes(groupBy)
  const { base, where, src } = useMemo(() => {
    const base: Params = { ...rangeParams(meta, range) }
    const prefilter = ['ts >= {from:DateTime} AND ts < {to:DateTime}', pumpClause(pumps, base)]
      .filter((c) => c !== '1').join(' AND ')
    const where = [prefilter, ...stateClauses(conds, base)]
    measures.forEach((m, i) => { base[`m${i}`] = m })
    const vars = [...measures, ...conds.filter((c) => c.column && c.values.length).map((c) => c.column),
      ...(isAttr ? [] : [groupBy])]
    const src = source(schema, vars, prefilter, base)
    return { base, where: where.join('\n  AND '), src }
  }, [meta, range, pumps, conds, measures, schema, groupBy, isAttr])

  const aggSql = AGGS[agg].sql
  const mCols = measures.map((_, i) => `${aggSql}({m${i}:Identifier}) AS m${i}`).join(',\n       ')

  const series = useQuery<Record<string, number>>(
    `SELECT toUnixTimestamp(toStartOfInterval(ts, toIntervalSecond({bucket:UInt32}))) AS t,
       ${mCols}
FROM ${src}
WHERE ${where}
GROUP BY t ORDER BY t`, base)

  const groupParams = { ...base, g: groupBy }
  const breakdown = useQuery<{ v: string | number; value: number; samples: number }>(
    isAttr
      ? `SELECT p.${groupBy} AS v, ${aggSql}({m0:Identifier}) AS value, count({m0:Identifier}) AS samples
FROM ${src} AS t
INNER JOIN heatpump.pumps AS p ON p.pump_id = t.pump_id
WHERE ${where.replace(/\bpump_id IN/g, 't.pump_id IN').replace(/\bts\b/g, 't.ts')}
GROUP BY v ORDER BY v`
      : `SELECT {g:Identifier} AS v, ${aggSql}({m0:Identifier}) AS value, count({m0:Identifier}) AS samples
FROM ${src}
WHERE ${where}
GROUP BY v ORDER BY v`, groupParams)

  const top = useQuery<{ pump_id: number; value: number; samples: number; model: string; firmware: string; country: string }>(
    `SELECT x.pump_id AS pump_id, x.value AS value, x.samples AS samples,
       p.model AS model, p.firmware AS firmware, p.country AS country
FROM (
  SELECT pump_id, ${aggSql}({m0:Identifier}) AS value, count({m0:Identifier}) AS samples
  FROM ${src}
  WHERE ${where}
  GROUP BY pump_id
  HAVING samples > 0 -- pumps whose model never reports the measurement
  ORDER BY value ${dir} LIMIT 15
) AS x
LEFT JOIN heatpump.pumps AS p USING pump_id
ORDER BY x.value ${dir}`, base)

  const m0 = meta.byName.get(measures[0])
  const groupVar = meta.byName.get(groupBy)
  const seriesDefs = measures.map((m, i) => ({ key: `m${i}`, label: m + unitSuffix(meta.byName.get(m)) }))

  return (
    <>
      <div className="card" style={{ marginBottom: 16 }}>
        <h2>1 · Which heat pumps, when</h2>
        <div className="filters">
          <RangePicker value={range} onChange={setRange} />
          <PumpPicker meta={meta} value={pumps} onChange={setPumps} />
        </div>
        <h2>2 · Filter by state</h2>
        <div className="filters">
          {conds.map((c, i) => (
            <StateFilter key={i} meta={meta} cond={c}
              onChange={(nc) => setConds(conds.map((x, j) => (j === i ? nc : x)))}
              onRemove={() => setConds(conds.filter((_, j) => j !== i))} />
          ))}
          {conds.length < 4 && (
            <button className="btn" onClick={() => setConds([...conds, { column: 'op_mode', values: [1] }])}>+ state filter</button>
          )}
        </div>
        <h2>3 · Aggregate measurements</h2>
        <div className="filters">
          {measures.map((m, i) => (
            <div key={i} className="row" style={{ alignItems: 'flex-end' }}>
              <VariablePicker label={`Measurement ${i + 1}`} variables={meta.measurements} value={m}
                onChange={(n) => setMeasures(measures.map((x, j) => (j === i ? n : x)))} />
              {measures.length > 1 && <button className="link" onClick={() => setMeasures(measures.filter((_, j) => j !== i))}>remove</button>}
            </div>
          ))}
          {measures.length < 4 && <button className="btn" onClick={() => setMeasures([...measures, 't_flow'])}>+ measurement</button>}
          <label className="field">
            Aggregation
            <select value={agg} onChange={(e) => setAgg(e.target.value as AggKey)}>
              {Object.entries(AGGS).map(([k, a]) => <option key={k} value={k}>{a.label}</option>)}
            </select>
          </label>
        </div>
      </div>

      <div className="card" style={{ marginBottom: 16 }}>
        <h2>{AGGS[agg].label} over time</h2>
        <p className="sub">One point per {rangeParams(meta, range).bucket / 60} min bucket, over all matching rows (pump-minutes).</p>
        {series.error ? <p className="error">{series.error}</p> : <TimeChart data={series.data} series={seriesDefs} />}
        <QueryInfo result={series.result} />
      </div>

      <div className="grid cols-2">
        <div className="card">
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <h2>{AGGS[agg].label} {measures[0]} by {groupBy}</h2>
            <label className="field">
              <select value={groupBy} onChange={(e) => setGroupBy(e.target.value)}>
                <optgroup label="Pump attribute">{PUMP_ATTRS.map((a) => <option key={a}>{a}</option>)}</optgroup>
                <optgroup label="Core state">{meta.states.filter((s) => s.core).map((s) => <option key={s.name}>{s.name}</option>)}</optgroup>
              </select>
            </label>
          </div>
          {breakdown.error ? <p className="error">{breakdown.error}</p> : (
            <BarsChart xKey="v" yKey="value" yLabel={measures[0] + unitSuffix(m0)}
              data={breakdown.data.map((r) => ({ ...r, v: isAttr ? String(r.v) : label(groupVar, r.v) }))} />
          )}
          <QueryInfo result={breakdown.result} />
        </div>
        <div className="card">
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <h2>{dir === 'ASC' ? 'Lowest' : 'Highest'} 15 pumps by {AGGS[agg].label.toLowerCase()} {measures[0]}</h2>
            <div className="seg">
              <button className={dir === 'ASC' ? 'active' : ''} onClick={() => setDir('ASC')}>Lowest</button>
              <button className={dir === 'DESC' ? 'active' : ''} onClick={() => setDir('DESC')}>Highest</button>
            </div>
          </div>
          <p className="sub">Click a pump to open it. Under-performers are where the service team looks first.</p>
          {top.error ? <p className="error">{top.error}</p> : (
            <table className="data">
              <thead><tr><th>Pump</th><th>Model</th><th>Firmware</th><th>Country</th><th className="num">{measures[0]}{unitSuffix(m0)}</th><th className="num">Samples</th></tr></thead>
              <tbody>
                {top.data.map((r) => (
                  <tr key={r.pump_id}>
                    <td><button className="link" onClick={() => onOpenPump(r.pump_id)}>#{r.pump_id}</button></td>
                    <td>{r.model}</td><td>{r.firmware}</td><td>{r.country}</td>
                    <td className="num">{fmtNum(r.value, 2)}</td><td className="num">{fmtNum(r.samples)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <QueryInfo result={top.result} />
        </div>
      </div>
    </>
  )
}

function StateFilter({ meta, cond, onChange, onRemove }: {
  meta: Meta; cond: StateCondition; onChange: (c: StateCondition) => void; onRemove: () => void
}) {
  const v = meta.byName.get(cond.column)
  const values = Object.keys(v?.value_labels ?? {}).map(Number).sort((a, b) => a - b)
  return (
    <div className="row" style={{ alignItems: 'flex-end', border: '1px solid var(--border)', borderRadius: 8, padding: 8 }}>
      <VariablePicker label="State column" variables={meta.states} value={cond.column}
        onChange={(column) => onChange({ column, values: [] })} />
      <label className="field">
        is one of
        <select multiple value={cond.values.map(String)} style={{ minWidth: 160 }}
          onChange={(e) => onChange({ ...cond, values: [...e.target.selectedOptions].map((o) => Number(o.value)) })}>
          {values.map((x) => <option key={x} value={x}>{x} · {label(v, x)}</option>)}
        </select>
      </label>
      <button className="link" onClick={onRemove}>remove</button>
    </div>
  )
}
