import { query } from './ch'
import { setCoreVariables, type Schema } from './source'

export interface Variable {
  position: number
  name: string
  kind: 'state' | 'measurement' | 'counter'
  unit: string
  subsystem: string
  description: string
  core: boolean
  value_labels: Record<string, string>
}

export interface Meta {
  variables: Variable[]
  byName: Map<string, Variable>
  states: Variable[]
  measurements: Variable[]
  models: string[]
  countries: string[]
  firmwares: string[]
  minTs: number // unix seconds
  maxTs: number
  pumps: number
}

export async function loadMeta(schema: Schema): Promise<Meta> {
  // The time range comes from the selected table (the narrow one may still be filling).
  const rangeSql = schema === 'wide'
    ? 'SELECT toUnixTimestamp(min(ts)) AS lo, toUnixTimestamp(max(ts)) AS hi FROM heatpump.telemetry'
    : "SELECT toUnixTimestamp(min(ts)) AS lo, toUnixTimestamp(max(ts)) AS hi FROM heatpump.telemetry_narrow WHERE var = 'op_mode'"
  const [vars, dims, range] = await Promise.all([
    query<Variable>(`SELECT position, name, kind, unit, subsystem, description, core, value_labels
                     FROM heatpump.variables FINAL ORDER BY position`),
    query<{ models: string[]; countries: string[]; firmwares: string[]; pumps: number }>(
      `SELECT arraySort(groupUniqArray(model)) AS models, arraySort(groupUniqArray(country)) AS countries,
              arraySort(groupUniqArray(firmware)) AS firmwares, count() AS pumps FROM heatpump.pumps FINAL`),
    query<{ lo: number; hi: number }>(rangeSql),
  ])
  const variables = vars.data
  setCoreVariables(variables.filter((v) => v.core).map((v) => v.name))
  return {
    variables,
    byName: new Map(variables.map((v) => [v.name, v])),
    states: variables.filter((v) => v.kind === 'state'),
    measurements: variables.filter((v) => v.kind !== 'state'),
    ...dims.data[0],
    minTs: range.data[0].lo,
    maxTs: range.data[0].hi,
  }
}

export const label = (v: Variable | undefined, value: number | string) =>
  v?.value_labels[String(value)] ?? String(value)

export const unitSuffix = (v: Variable | undefined) => (v?.unit ? ` [${v.unit}]` : '')

// Time ranges are relative to the newest data, so backfilled demos work too.
export const RANGES = [
  { key: '1h', label: 'Last hour', seconds: 3600, bucket: 60 },
  { key: '6h', label: '6 hours', seconds: 6 * 3600, bucket: 300 },
  { key: '24h', label: '24 hours', seconds: 86400, bucket: 900 },
  { key: '7d', label: '7 days', seconds: 7 * 86400, bucket: 3600 },
  { key: '30d', label: '30 days', seconds: 30 * 86400, bucket: 6 * 3600 },
] as const
export type RangeKey = (typeof RANGES)[number]['key']

export function rangeParams(meta: Meta, key: RangeKey) {
  const r = RANGES.find((x) => x.key === key)!
  const to = meta.maxTs + 1
  return { from: Math.max(meta.minTs, to - r.seconds), to, bucket: r.bucket }
}
