import type { Params } from './ch'

export type Schema = 'wide' | 'narrow'

const NAME = /^[a-z][a-z0-9_]*$/

/**
 * The FROM source for telemetry, as a "virtual wide table" with columns pump_id, ts
 * and one column per requested variable.
 *
 * wide:   the telemetry table itself.
 * narrow: a pivot over telemetry_narrow. Only the requested variables are read
 *         (var is the first sort key), then re-assembled per (pump_id, ts). This
 *         GROUP BY is the inherent extra cost of the narrow schema whenever a query
 *         combines two variables of the same pump-minute, e.g. "cop where compressor_on = 1".
 *
 * `prefilter` should hold the time/pump conditions so the narrow scan is pruned early.
 */
export function source(schema: Schema, vars: string[], prefilter: string, params: Params): string {
  if (schema === 'wide') return 'heatpump.telemetry'
  const uniq = [...new Set(vars)]
  for (const v of uniq) if (!NAME.test(v)) throw new Error(`invalid variable name: ${v}`)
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
  const cols = uniq.map((v) => `anyIf(value, var = '${v}') AS ${v}`).join(',\n         ')
  return `(
  SELECT pump_id, ts,
         ${cols}
  FROM heatpump.telemetry_narrow
  WHERE var IN {nvars:Array(String)} AND ${prefilter}
  GROUP BY pump_id, ts
)`
}

export const TABLE: Record<Schema, string> = { wide: 'heatpump.telemetry', narrow: 'heatpump.telemetry_narrow' }
