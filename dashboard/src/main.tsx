import { StrictMode, useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { loadMeta, type Meta } from './meta'
import { Explorer } from './pages/Explorer'
import { Fleet } from './pages/Fleet'
import { Pump } from './pages/Pump'
import { Schemas } from './pages/Schemas'
import { TABLE, type Schema } from './source'

const SCHEMA_LABEL: Record<Schema, string> = { map: 'Map', wide: 'Wide', narrow: 'Narrow' }
import './styles.css'

type Tab = 'fleet' | 'explorer' | 'pump' | 'schemas'

const TABS: Record<Tab, string> = {
  fleet: 'Fleet overview', explorer: 'State × measurement explorer', pump: 'Pump detail', schemas: 'Schemas',
}

function initialSchema(): Schema {
  // map is the live table (hpgen stream --schema map); wide and narrow are kept for comparison
  try {
    const s = localStorage.getItem('schema')
    return s === 'wide' || s === 'narrow' ? s : 'map'
  } catch { return 'map' }
}

function App() {
  const [schema, setSchemaState] = useState<Schema>(initialSchema)
  const [meta, setMeta] = useState<Meta>()
  const [error, setError] = useState<string>()
  const [tab, setTab] = useState<Tab>('fleet')
  const [pumpId, setPumpId] = useState(1)

  const setSchema = (s: Schema) => {
    setSchemaState(s)
    try { localStorage.setItem('schema', s) } catch { /* per-viewer convenience only */ }
  }

  const refresh = useCallback(
    () => loadMeta(schema).then((m) => { setMeta(m); setError(undefined) }).catch((e) => setError(String(e.message ?? e))),
    [schema],
  )
  useEffect(() => {
    refresh()
    const id = setInterval(refresh, 60_000) // pick up streamed data
    return () => clearInterval(id)
  }, [refresh])

  const openPump = (id: number) => { setPumpId(id); setTab('pump') }

  return (
    <>
      <header className="top">
        <h1>Heat Pump Fleet</h1>
        <nav className="tabs">
          {(Object.keys(TABS) as Tab[]).map((t) => (
            <button key={t} className={tab === t ? 'active' : ''} onClick={() => setTab(t)}>{TABS[t]}</button>
          ))}
        </nav>
        <div className="field" style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
          Schema
          <div className="seg" title="Run every query against the map (core columns + maps of sparse variables, the live table), the wide (one column per variable) or the narrow (one row per value) table">
            {(['map', 'wide', 'narrow'] as Schema[]).map((s) => (
              <button key={s} className={schema === s ? 'active' : ''} onClick={() => setSchema(s)}>
                {SCHEMA_LABEL[s]}
              </button>
            ))}
          </div>
        </div>
        {meta && (
          <span className="meta">
            {meta.pumps.toLocaleString()} pumps · {meta.variables.length.toLocaleString()} variables ·
            {' '}{TABLE[schema].replace('heatpump.', '')}: {meta.maxTs
              ? `${new Date(meta.minTs * 1000).toLocaleString()} – ${new Date(meta.maxTs * 1000).toLocaleString()}`
              : 'empty'}
          </span>
        )}
      </header>
      <main>
        {error && <p className="error">Could not reach ClickHouse: {error}</p>}
        {tab === 'schemas' && <Schemas />}
        {tab !== 'schemas' && meta && !meta.maxTs && (
          <p className="muted">
            No data in this table yet. Run <code>hpgen backfill</code> / <code>hpgen stream</code>
            {schema === 'narrow' && <> or <code>hpgen derive-narrow</code></>}
            {schema === 'map' && <> with <code>--schema map</code>, after <code>tools/map_table.py --buckets</code></>}.
          </p>
        )}
        {tab !== 'schemas' && meta && meta.maxTs > 0 && (
          // key: remount pages when the schema changes so every panel re-queries
          <div key={schema}>
            {tab === 'fleet' && <Fleet meta={meta} schema={schema} onOpenPump={openPump} />}
            {tab === 'explorer' && <Explorer meta={meta} schema={schema} onOpenPump={openPump} />}
            {tab === 'pump' && <Pump meta={meta} schema={schema} pumpId={pumpId} onChangePump={setPumpId} />}
          </div>
        )}
      </main>
    </>
  )
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)
