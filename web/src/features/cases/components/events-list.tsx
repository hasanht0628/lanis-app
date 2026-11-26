import { ChevronDown } from 'lucide-react'
import { useState } from 'react'

import type { EventView } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { formatDateTime } from '@/lib/format'

/** The case's append-only history, newest first. Payloads are expandable. */
export function EventsList({ events }: { events: EventView[] }) {
  if (events.length === 0) return <p className="text-muted-foreground text-sm">No events.</p>
  return (
    <ol className="divide-y rounded-md border">
      {events.map((e) => (
        <EventRow key={e.id} event={e} />
      ))}
    </ol>
  )
}

function EventRow({ event }: { event: EventView }) {
  const [open, setOpen] = useState(false)
  const hasPayload = Object.keys(event.payload).length > 0
  return (
    <li className="p-3">
      <button
        type="button"
        className="flex w-full flex-wrap items-center gap-2 text-left"
        onClick={() => setOpen(!open)}
        disabled={!hasPayload}
        aria-expanded={open}
      >
        <span className="font-mono text-xs">{event.event_type}</span>
        <Badge variant="outline" className="text-[11px]">
          {event.actor_type}
        </Badge>
        <span className="flex-1" />
        <span className="text-muted-foreground text-xs">{formatDateTime(event.occurred_at)}</span>
        {hasPayload && (
          <ChevronDown className={`size-4 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
        )}
      </button>
      {open && (
        <pre className="bg-muted mt-2 max-h-80 overflow-auto rounded p-3 text-xs">
          {JSON.stringify(event.payload, null, 2)}
        </pre>
      )}
    </li>
  )
}
