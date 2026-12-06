// Minimal ClickHouse HTTP client. All user input goes in as typed query
// parameters ({name:Type}, incl. {col:Identifier}), never by string concatenation.

export type ParamValue = string | number | (string | number)[]
export type Params = Record<string, ParamValue>

export interface QueryStats {
  elapsed: number
  rows_read: number
  bytes_read: number
  memory_usage?: number // peak query memory, from the X-ClickHouse-Summary header
}

export interface QueryResult<T> {
  data: T[]
  statistics: QueryStats
  sql: string
  params: Params
}

function encodeParam(v: ParamValue): string {
  if (Array.isArray(v)) {
    return '[' + v.map((x) => (typeof x === 'number' ? String(x) : `'${x.replace(/\\/g, '\\\\').replace(/'/g, "\\'")}'`)).join(',') + ']'
  }
  return String(v)
}

export async function query<T = Record<string, unknown>>(sql: string, params: Params = {}): Promise<QueryResult<T>> {
  const qs = new URLSearchParams({
    default_format: 'JSON', output_format_json_quote_64bit_integers: '0',
    wait_end_of_query: '1', // so X-ClickHouse-Summary carries final stats incl. peak memory
  })
  for (const [k, v] of Object.entries(params)) qs.set(`param_${k}`, encodeParam(v))
  const res = await fetch(`/ch/?${qs}`, { method: 'POST', body: sql })
  const text = await res.text()
  if (!res.ok) throw new Error(text.split('(version')[0].trim())
  const json = JSON.parse(text)
  const statistics: QueryStats = { ...json.statistics }
  try {
    const summary = JSON.parse(res.headers.get('X-ClickHouse-Summary') ?? '{}')
    if (summary.memory_usage != null) statistics.memory_usage = Number(summary.memory_usage)
  } catch { /* header is optional */ }
  return { data: json.data as T[], statistics, sql, params }
}

export const fmtBytes = (b: number) => {
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++ }
  return `${b.toFixed(b < 10 && i > 0 ? 1 : 0)} ${u[i]}`
}

// ClickHouse's JSON output writes NaN (e.g. avg over zero rows) as null.
export const fmtNum = (n: number | null | undefined, digits = 0) =>
  n == null || !Number.isFinite(Number(n))
    ? '–'
    : Number(n).toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: digits })
