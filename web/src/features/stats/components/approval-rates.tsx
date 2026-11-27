import type { ApprovalStats } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { formatPercent, formatSeconds } from '@/lib/format'

/**
 * Approval rate per approval step: of the times the automation stopped to ask a person, the
 * share they approved as it was. A meter list: one bar per step, each against its own total.
 * A rate near 100% over many decisions is the evidence a step may no longer need a person;
 * a lower rate means people are still catching things there.
 */
export function ApprovalRates({ approvals }: { approvals: ApprovalStats[] }) {
  if (approvals.length === 0) {
    return <p className="text-muted-foreground text-sm">No approvals were requested in this period.</p>
  }
  return (
    <ul className="viz-root space-y-5">
      {approvals.map((a) => (
        <li key={a.rule} className="space-y-2">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <span className="font-medium">{a.title}</span>
            {a.kind === 'document' && <Badge variant="secondary">Document</Badge>}
            <span className="text-muted-foreground font-mono text-xs">{a.rule}</span>
            <span className="flex-1" />
            <span className="text-lg font-semibold">{formatPercent(a.approval_rate)}</span>
            <span className="text-muted-foreground text-sm">
              {a.approved} of {a.decided} approved
            </span>
          </div>
          <div
            className="h-2 w-full overflow-hidden rounded-full"
            style={{ background: 'var(--viz-track)' }}
            role="meter"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={a.approval_rate == null ? undefined : Math.round(a.approval_rate * 100)}
            aria-label={`${a.title}: approval rate`}
          >
            <div className="h-full rounded-full" style={{ width: `${(a.approval_rate ?? 0) * 100}%`, background: 'var(--viz-series-1)' }} />
          </div>
          <p className="text-muted-foreground text-xs">
            {a.changes_requested} changes requested · {a.rejected} rejected · {a.pending} waiting ·{' '}
            {a.withdrawn} withdrawn · median wait {formatSeconds(a.median_wait_seconds)} · median
            active review {formatSeconds(a.median_active_review_seconds)} ({a.reviews_tracked} tracked)
          </p>
          {a.by_workflow_version.length > 1 && (
            <p className="text-muted-foreground text-xs">
              By workflow version:{' '}
              {a.by_workflow_version
                .map((v) => `v${v.workflow_version ?? '?'} ${formatPercent(v.approval_rate)} (${v.approved}/${v.decided})`)
                .join(' · ')}
            </p>
          )}
        </li>
      ))}
    </ul>
  )
}
