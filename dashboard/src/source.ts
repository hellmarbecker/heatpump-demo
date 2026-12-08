import type { Params } from './ch'

export type Schema = 'wide' | 'narrow' | 'map'

const NAME = /^[a-z][a-z0-9_]*$/

// Core variables are in every report; any other one may be missing from a pump-minute.
const ALWAYS_PRESENT = new Set<string>()
// In the map table the sparse variables are keys of one map per kind.
const MAP_OF = new Map<string, string>()
export function setCatalog(vars: { name: string; kind: string; core: boolean }[]) {
  ALWAYS_PRESENT.clear()
  MAP_OF.clear()
  for (const v of vars) {
    if (v.core) ALWAYS_PRESENT.add(v.name)
    else MAP_OF.set(v.name, v.kind === 'state' ? 'states' : 'measurements')
  }
}

/**
 * The FROM source for telemetry, as a "virtual wide table" with columns pump_id, ts
 * and one column per requested variable.
 *
 * wide:   the telemetry table itself.
 * narrow: a pivot over telemetry_narrow. Only the requested variables are read
 *         (var is the first sort key), then re-assembled per (pump_id, ts). This
 *         GROUP BY is the inherent extra cost of the narrow schema whenever a query
 *         combines two variables of the same pump-minute, e.g. "cop where compressor_on = 1".
 *         Unreported values have no narrow row; the pivot turns them into NULL, as in
 *         the wide table.
 *
 * map:    the hybrid table telemetry_map_b: core variables are columns, the sparse ones
 *         are read as measurements['name'] / states['name']. Map values are Nullable, so a
 *         missing key is NULL (as in the wide table), and with_buckets serialization reads
 *         only the bucket holding that key.
 *
 * `prefilter` should hold the time/pump conditions so the narrow scan is pruned early.
 */
export function source(schema: Schema, vars: string[], prefilter: string, params: Params): string {
  if (schema === 'wide') return 'heatpump.telemetry'
  const uniq = [...new Set(vars)]
  for (const v of uniq) if (!NAME.test(v)) throw new Error(`invalid variable name: ${v}`)
  if (schema === 'map') {
    const cols = uniq.map((v) => (MAP_OF.has(v) ? `${MAP_OF.get(v)}['${v}'] AS ${v}` : v)).join(', ')
    return `(
  SELECT pump_id, ts${cols ? `, ${cols}` : ''}
  FROM heatpump.telemetry_map_b
  WHERE ${prefilter}
)`
  }
  params.nvars = uniq
  if (uniq.length === 1) {
    // One variable: rows are already one per (pump_id, ts), so no pivot is needed.
    // This is the narrow schema's best case.
    return `(
  SELECT pump_id, ts, value AS ${uniq[0]}
  FROM heatpump.telemetry_narrow
  WHERE var IN {nvars:Array(String)} AND ${prefilter}
)`
  }
  // Variable names come from the catalog and are validated above, so inlining them as
  // aliases is safe; their values are still matched via the {nvars} parameter.
  // anyIf on a plain Float64 would return 0 for a missing value, so non-core variables
  // go through toNullable (NULL when the pump-minute has no row for them).
  const cols = uniq
    .map((v) => (ALWAYS_PRESENT.has(v)
      ? `anyIf(value, var = '${v}') AS ${v}`
      : `anyIf(toNullable(value), var = '${v}') AS ${v}`))
    .join(',\n         ')
  return `(
  SELECT pump_id, ts,
         ${cols}
  FROM heatpump.telemetry_narrow
  WHERE var IN {nvars:Array(String)} AND ${prefilter}
  GROUP BY pump_id, ts
)`
}

export const TABLE: Record<Schema, string> = {
  wide: 'heatpump.telemetry', narrow: 'heatpump.telemetry_narrow', map: 'heatpump.telemetry_map_b',
}
