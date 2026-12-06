import { fmtBytes, fmtNum, type QueryResult } from '../ch'

// Shows what ClickHouse actually did: the columnar point of the wide schema is
// that a query touching 3 of 1,800 columns reads only those 3.
export function QueryInfo({ result }: { result?: QueryResult<unknown> }) {
  if (!result) return null
  const s = result.statistics
  const params = Object.entries(result.params)
  return (
    <details className="qinfo">
      <summary>
        {fmtNum(s.elapsed * 1000, 0)} ms · {fmtNum(s.rows_read)} rows · {fmtBytes(s.bytes_read)} read{s.memory_usage != null ? ` · ${fmtBytes(s.memory_usage)} memory` : ''} — show SQL
      </summary>
      <pre>{result.sql.trim()}</pre>
      {params.length > 0 && (
        <pre>{params.map(([k, v]) => `${k} = ${JSON.stringify(v)}`).join('\n')}</pre>
      )}
    </details>
  )
}
