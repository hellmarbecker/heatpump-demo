import { useEffect, useState } from 'react'
import { query, type Params, type QueryResult } from './ch'

/** Runs a query whenever sql/params change; null sql = skip. */
export function useQuery<T>(sql: string | null, params: Params, deps: unknown[] = []) {
  const [result, setResult] = useState<QueryResult<T>>()
  const [error, setError] = useState<string>()
  const [loading, setLoading] = useState(false)
  const key = JSON.stringify([sql, params, deps])
  useEffect(() => {
    if (!sql) return
    let cancelled = false
    setLoading(true)
    query<T>(sql, params)
      .then((r) => { if (!cancelled) { setResult(r); setError(undefined) } })
      .catch((e) => { if (!cancelled) setError(String(e.message ?? e)) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  return { result, data: result?.data ?? [], error, loading }
}
