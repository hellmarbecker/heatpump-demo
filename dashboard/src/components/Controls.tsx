import { useState } from 'react'
import { RANGES, type Meta, type RangeKey, type Variable } from '../meta'
import type { PumpSelection } from '../sql'

export function RangePicker({ value, onChange }: { value: RangeKey; onChange: (r: RangeKey) => void }) {
  return (
    <div className="field">
      Time range
      <div className="seg">
        {RANGES.map((r) => (
          <button key={r.key} className={r.key === value ? 'active' : ''} onClick={() => onChange(r.key)}>{r.label}</button>
        ))}
      </div>
    </div>
  )
}

function Multi({ label, options, value, onChange }: {
  label: string; options: string[]; value: string[]; onChange: (v: string[]) => void
}) {
  return (
    <label className="field">
      {label} {value.length ? `(${value.length})` : '(all)'}
      <select multiple value={value} onChange={(e) => onChange([...e.target.selectedOptions].map((o) => o.value))}>
        {options.map((o) => <option key={o}>{o}</option>)}
      </select>
    </label>
  )
}

export function PumpPicker({ meta, value, onChange }: {
  meta: Meta; value: PumpSelection; onChange: (s: PumpSelection) => void
}) {
  const [idText, setIdText] = useState(value.ids.join(', '))
  const applyIds = () => {
    const ids = idText.split(/[\s,;]+/).map(Number).filter((n) => Number.isInteger(n) && n > 0)
    onChange({ ...value, ids })
  }
  return (
    <>
      <div className="field">
        Heat pumps
        <div className="seg">
          {(['all', 'attrs', 'ids'] as const).map((m) => (
            <button key={m} className={value.mode === m ? 'active' : ''} onClick={() => onChange({ ...value, mode: m })}>
              {{ all: `All ${meta.pumps.toLocaleString()}`, attrs: 'By attribute', ids: 'By ID' }[m]}
            </button>
          ))}
        </div>
      </div>
      {value.mode === 'ids' && (
        <label className="field">
          Pump IDs (comma separated, Enter to apply)
          <input value={idText} placeholder="e.g. 17, 42, 311" onChange={(e) => setIdText(e.target.value)}
            onBlur={applyIds} onKeyDown={(e) => e.key === 'Enter' && applyIds()} style={{ minWidth: 220 }} />
        </label>
      )}
      {value.mode === 'attrs' && (
        <>
          <Multi label="Source" options={meta.sources} value={value.sources} onChange={(sources) => onChange({ ...value, sources })} />
          <Multi label="Model" options={meta.models} value={value.models} onChange={(models) => onChange({ ...value, models })} />
          <Multi label="Firmware" options={meta.firmwares} value={value.firmwares} onChange={(firmwares) => onChange({ ...value, firmwares })} />
          <Multi label="Country" options={meta.countries} value={value.countries} onChange={(countries) => onChange({ ...value, countries })} />
        </>
      )}
    </>
  )
}

/** Searchable picker over (up to 1,500) variables using a datalist. */
export function VariablePicker({ label, variables, value, onChange, allowEmpty }: {
  label: string; variables: Variable[]; value: string; onChange: (name: string) => void; allowEmpty?: boolean
}) {
  const [text, setText] = useState(value)
  const listId = `dl-${label.replace(/\W/g, '')}-${variables.length}`
  const commit = (t: string) => {
    if (variables.some((v) => v.name === t) || (allowEmpty && t === '')) onChange(t)
    else setText(value)
  }
  return (
    <label className="field">
      {label}
      <input list={listId} value={text} placeholder="type to search…" style={{ minWidth: 200 }}
        onChange={(e) => { setText(e.target.value); if (variables.some((v) => v.name === e.target.value)) onChange(e.target.value) }}
        onBlur={(e) => commit(e.target.value)} />
      <datalist id={listId}>
        {variables.map((v) => (
          <option key={v.name} value={v.name}>{v.description}{v.unit ? ` [${v.unit}]` : ''}</option>
        ))}
      </datalist>
    </label>
  )
}
