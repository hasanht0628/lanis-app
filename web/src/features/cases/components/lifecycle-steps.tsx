import { Bot, FileText, Gavel } from 'lucide-react'
import { Link } from 'react-router'

import type { PlanView, StepView } from '@/api/types'
import { StatusBadge } from '@/components/common/status-badge'
import { formatDateTime, humanize } from '@/lib/format'

/** The steps a case's lifecycle ran, oldest first, with what each one decided. */
export function LifecycleSteps({ plan }: { plan: PlanView }) {
  if (plan.steps.length === 0) return <p className="text-muted-foreground text-sm">No steps yet.</p>
  return (
    <ol className="space-y-1">
      {withStageHeaders(plan.steps).map(({ step, header }) => (
        <li key={step.task_id}>
          {header && (
            <p className="text-muted-foreground mt-4 mb-1 text-xs font-semibold tracking-wide uppercase">
              {humanize(header)}
            </p>
          )}
          <StepRow step={step} />
        </li>
      ))}
    </ol>
  )
}

/** A stage heading before the first step of each stage (escalations stay under their stage). */
function withStageHeaders(steps: StepView[]): { step: StepView; header: string | null }[] {
  const rows: { step: StepView; header: string | null }[] = []
  let current: string | null | undefined
  for (const step of steps) {
    const starts = step.kind !== 'escalation' && step.stage && step.stage !== current
    rows.push({ step, header: starts ? step.stage! : null })
    if (step.kind !== 'escalation') current = step.stage
  }
  return rows
}

function StepRow({ step }: { step: StepView }) {
  const escalation = step.kind === 'escalation'
  return (
    <div
      className={
        escalation
          ? 'rounded-md border border-red-300 bg-red-50 p-3 dark:border-red-900 dark:bg-red-950/40'
          : 'rounded-md border p-3'
      }
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium">{escalation ? 'Needs attention' : step.title}</span>
        {step.kind && !escalation && (
          <span className="text-muted-foreground text-xs">{humanize(step.kind)}</span>
        )}
        <span className="flex-1" />
        {step.outcome ? <StatusBadge value={step.outcome} /> : <StatusBadge value={step.status} />}
      </div>
      {step.detail && <p className="text-muted-foreground mt-1 text-sm">{step.detail}</p>}
      <div className="text-muted-foreground mt-1 flex flex-wrap items-center gap-3 text-xs">
        <span>{formatDateTime(step.completed_at ?? step.created_at)}</span>
        {step.approval_id && (
          <Link className="inline-flex items-center gap-1 underline-offset-4 hover:underline" to={`/approvals/${step.approval_id}`}>
            <Gavel className="size-3" aria-hidden /> Approval ({humanize(step.approval_status)})
          </Link>
        )}
        {step.execution_id && (
          <Link className="inline-flex items-center gap-1 underline-offset-4 hover:underline" to={`/agents?run=${step.execution_id}`}>
            <Bot className="size-3" aria-hidden /> Agent run
          </Link>
        )}
        {step.document_id && (
          <span className="inline-flex items-center gap-1">
            <FileText className="size-3" aria-hidden /> Document
          </span>
        )}
      </div>
    </div>
  )
}
