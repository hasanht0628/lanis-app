import { CheckCircle2, CircleHelp, XCircle } from 'lucide-react'

import type { ChecklistView as Checklist } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { humanize, tokens } from '@/lib/format'

const ICON = {
  supported: <CheckCircle2 className="size-4 text-emerald-600" aria-label="Supported" />,
  contradicted: <XCircle className="size-4 text-red-600" aria-label="Contradicted" />,
  unknown: <CircleHelp className="size-4 text-amber-600" aria-label="Unknown" />,
} as const

/** The Pre-demand Checklist Agent's answer: each item, what the records show, and citations. */
export function ChecklistView({ checklist }: { checklist: Checklist }) {
  const supported = checklist.items.filter((i) => i.status === 'supported').length
  return (
    <div className="space-y-4">
      <p className="text-sm">
        <span className="font-medium">
          {supported}/{checklist.items.length} supported
        </span>
        {checklist.summary && <span className="text-muted-foreground"> · {checklist.summary}</span>}
      </p>
      <ol className="divide-y rounded-md border">
        {checklist.items.map((item) => (
          <li key={item.key} className="flex gap-3 p-3">
            <span className="mt-0.5">{ICON[item.status as keyof typeof ICON] ?? ICON.unknown}</span>
            <div className="min-w-0 flex-1 space-y-1">
              <p className="text-sm font-medium">{humanize(item.key)}</p>
              <p className="text-muted-foreground text-sm">{item.note}</p>
              {item.sources.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {item.sources.map((source, i) => (
                    <Badge key={i} variant="outline" className="font-mono text-[11px]">
                      {String(source.table)}:{String(source.id).slice(0, 8)}
                    </Badge>
                  ))}
                </div>
              )}
            </div>
          </li>
        ))}
      </ol>
      {checklist.mismatches.length > 0 && (
        <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm dark:border-amber-900 dark:bg-amber-950/40">
          <p className="mb-1 font-medium">Mismatches the agent found</p>
          <ul className="list-disc space-y-1 pl-5">
            {checklist.mismatches.map((m, i) => (
              <li key={i}>{typeof m === 'string' ? m : JSON.stringify(m)}</li>
            ))}
          </ul>
        </div>
      )}
      <p className="text-muted-foreground text-xs">
        {checklist.model ? `${String(checklist.model.model ?? '')} · ` : ''}
        {tokens(checklist.usage)} · The agent reports what the records show; the attorney decides.
      </p>
    </div>
  )
}
