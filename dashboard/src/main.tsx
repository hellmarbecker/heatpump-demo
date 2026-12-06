import { StrictMode, useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { loadMeta, type Meta } from './meta'
import { Explorer } from './pages/Explorer'
import { Fleet } from './pages/Fleet'
import { Pump } from './pages/Pump'
import './styles.css'

type Tab = 'fleet' | 'explorer' | 'pump'

function App() {
  const [meta, setMeta] = useState<Meta>()
  const [error, setError] = useState<string>()
  const [tab, setTab] = useState<Tab>('fleet')
  const [pumpId, setPumpId] = useState(1)

  const refresh = useCallback(() => loadMeta().then(setMeta).catch((e) => setError(String(e.message ?? e))), [])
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
          {(['fleet', 'explorer', 'pump'] as Tab[]).map((t) => (
            <button key={t} className={tab === t ? 'active' : ''} onClick={() => setTab(t)}>
              {{ fleet: 'Fleet overview', explorer: 'State × measurement explorer', pump: 'Pump detail' }[t]}
            </button>
          ))}
        </nav>
        {meta && (
          <span className="meta">
            {meta.pumps.toLocaleString()} pumps · {meta.variables.length.toLocaleString()} variables ·
            data {new Date(meta.minTs * 1000).toLocaleString()} – {new Date(meta.maxTs * 1000).toLocaleString()}
          </span>
        )}
      </header>
      <main>
        {error && <p className="error">Could not reach ClickHouse: {error}</p>}
        {meta && !meta.maxTs && <p className="muted">No telemetry yet — run <code>hpgen backfill</code> or <code>hpgen stream</code>.</p>}
        {meta && meta.maxTs > 0 && (
          <>
            {tab === 'fleet' && <Fleet meta={meta} onOpenPump={openPump} />}
            {tab === 'explorer' && <Explorer meta={meta} onOpenPump={openPump} />}
            {tab === 'pump' && <Pump meta={meta} pumpId={pumpId} onChangePump={setPumpId} />}
          </>
        )}
      </main>
    </>
  )
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)
