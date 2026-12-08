import type { Params } from './ch'

export interface PumpSelection {
  mode: 'all' | 'ids' | 'attrs'
  ids: number[]
  models: string[]
  countries: string[]
  firmwares: string[]
  sources: string[]
}

export const ALL_PUMPS: PumpSelection = { mode: 'all', ids: [], models: [], countries: [], firmwares: [], sources: [] }

/** WHERE fragment restricting telemetry to a set of pumps. Adds its params. */
export function pumpClause(sel: PumpSelection, params: Params): string {
  if (sel.mode === 'ids' && sel.ids.length) {
    params.pump_ids = sel.ids
    return 'pump_id IN {pump_ids:Array(UInt32)}'
  }
  if (sel.mode === 'attrs') {
    const conds: string[] = []
    if (sel.models.length) { params.models = sel.models; conds.push('model IN {models:Array(String)}') }
    if (sel.countries.length) { params.countries = sel.countries; conds.push('country IN {countries:Array(String)}') }
    if (sel.firmwares.length) { params.firmwares = sel.firmwares; conds.push('firmware IN {firmwares:Array(String)}') }
    if (sel.sources.length) { params.sources = sel.sources; conds.push('source IN {sources:Array(String)}') }
    // pump_id is the first key column of telemetry, so this IN-set prunes granules.
    if (conds.length) return `pump_id IN (SELECT pump_id FROM heatpump.pumps WHERE ${conds.join(' AND ')})`
  }
  return '1'
}

export interface StateCondition { column: string; values: number[] }

export function stateClauses(conds: StateCondition[], params: Params): string[] {
  return conds
    .filter((c) => c.column && c.values.length)
    .map((c, i) => {
      params[`s${i}`] = c.column
      params[`s${i}v`] = c.values
      return `{s${i}:Identifier} IN {s${i}v:Array(UInt16)}`
    })
}

// Aggregate functions can't be query parameters, so they come from a fixed list.
export const AGGS = {
  avg: { label: 'Average', sql: 'avg' },
  min: { label: 'Minimum', sql: 'min' },
  max: { label: 'Maximum', sql: 'max' },
  p95: { label: '95th percentile', sql: 'quantile(0.95)' },
  sum: { label: 'Sum', sql: 'sum' },
} as const
export type AggKey = keyof typeof AGGS

export const PUMP_ATTRS = ['source', 'model', 'firmware', 'country'] as const
