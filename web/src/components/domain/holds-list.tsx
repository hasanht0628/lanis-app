import type { ReactNode } from 'react'

import type { HoldView } from '@/api/types'
import { StatusBadge } from '@/components/common/status-badge'
import { Badge } from '@/components/ui/badge'
import { formatDateTime, humanize } from '@/lib/format'

/** Holds on a case and what each one blocks. `action` renders e.g. a release button. */
export function HoldsList({
  holds,
  action,
}: {
  holds: HoldView[]
  action?: (hold: HoldView) => ReactNode
}) {
  if (holds.length === 0) return <p className="text-muted-foreground text-sm">No holds.</p>
  return (
    <ul className="divide-y rounded-md border">
      {holds.map((h) => (
        <li key={h.id} className="space-y-2 p-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium">{humanize(h.hold_type)}</span>
            <StatusBadge value={h.status} />
            <span className="text-muted-foreground text-xs">since {formatDateTime(h.opened_at)}</span>
            <span className="flex-1" />
            {h.status === 'active' && action?.(h)}
          </div>
          {h.reason && <p className="text-muted-foreground text-sm">{h.reason}</p>}
          {h.restricts.length > 0 && (
            <div className="flex flex-wrap items-center gap-1 text-xs">
              <span className="text-muted-foreground">Blocks:</span>
              {h.restricts.map((r) => (
                <Badge key={r} variant="outline">
                  {humanize(r)}
                </Badge>
              ))}
            </div>
          )}
          {h.resolved_by && (
            <p className="text-muted-foreground text-xs">
              Released by {h.resolved_by.display_name} · {formatDateTime(h.resolved_at)}
            </p>
          )}
        </li>
      ))}
    </ul>
  )
}
