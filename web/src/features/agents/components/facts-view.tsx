import { humanize } from '@/lib/format'

type Fact = Record<string, unknown> & { note_lines?: number[] }

/** The Notes Extraction Agent's output: only the facts it found, with their note lines. */
export function FactsView({ facts }: { facts: Record<string, unknown> }) {
  const found = Object.entries(facts).filter(([, value]) =>
    Array.isArray(value) ? value.length > 0 : value !== null && value !== undefined,
  )
  if (found.length === 0) return <p className="text-muted-foreground text-sm">No facts found in the notes.</p>
  return (
    <ul className="divide-y rounded-md border">
      {found.map(([name, value]) =>
        (Array.isArray(value) ? value : [value]).map((fact, i) => (
          <li key={`${name}-${i}`} className="p-3 text-sm">
            <div className="flex flex-wrap items-baseline gap-2">
              <span className="font-medium">{humanize(name)}</span>
              {(fact as Fact).note_lines && (
                <span className="text-muted-foreground text-xs">
                  note line {(fact as Fact).note_lines!.join(', ')}
                </span>
              )}
            </div>
            <p className="text-muted-foreground mt-1">
              {Object.entries(fact as Fact)
                .filter(([k, v]) => k !== 'note_lines' && v !== null && v !== '')
                .map(([k, v]) => `${humanize(k)}: ${String(v)}`)
                .join(' · ')}
            </p>
          </li>
        )),
      )}
    </ul>
  )
}
