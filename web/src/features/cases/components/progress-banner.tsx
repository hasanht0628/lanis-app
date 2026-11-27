import { Activity, AlertTriangle, Clock, Hourglass, PauseCircle } from 'lucide-react'
import { Link } from 'react-router'

import type { LifecycleProgress } from '@/api/types'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { formatDateTime, humanize } from '@/lib/format'

/** What the running workflow is doing right now (from the live query). */
export function ProgressBanner({ progress }: { progress: LifecycleProgress | null | undefined }) {
  if (progress === undefined) return null
  if (progress === null) {
    return (
      <Alert>
        <PauseCircle aria-hidden />
        <AlertTitle>No live lifecycle</AlertTitle>
        <AlertDescription>
          The lifecycle is not running for this case, or the worker is not answering. The steps below
          are what was recorded.
        </AlertDescription>
      </Alert>
    )
  }
  const where = [progress.stage && humanize(progress.stage), progress.step && humanize(progress.step)]
    .filter(Boolean)
    .join(' › ')
  switch (progress.state) {
    case 'awaiting_approval':
      return (
        <Alert>
          <Hourglass aria-hidden />
          <AlertTitle>Waiting for a decision · {where}</AlertTitle>
          <AlertDescription>
            {progress.pending_approval_id && (
              <Link className="underline underline-offset-4" to={`/approvals/${progress.pending_approval_id}`}>
                Open the approval
              </Link>
            )}
          </AlertDescription>
        </Alert>
      )
    case 'blocked':
      return (
        <Alert>
          <PauseCircle aria-hidden />
          <AlertTitle>Blocked by a hold · {where}</AlertTitle>
          <AlertDescription>{(progress.blocked_by ?? []).join(', ')}</AlertDescription>
        </Alert>
      )
    case 'escalated':
      return (
        <Alert variant="destructive">
          <AlertTriangle aria-hidden />
          <AlertTitle>Needs a person · {where}</AlertTitle>
          <AlertDescription>{progress.escalation_reason}</AlertDescription>
        </Alert>
      )
    case 'waiting':
      return (
        <Alert>
          <Clock aria-hidden />
          <AlertTitle>Waiting · {where}</AlertTitle>
          <AlertDescription>Until {formatDateTime(progress.waiting_until)}</AlertDescription>
        </Alert>
      )
    default:
      return (
        <Alert>
          <Activity aria-hidden />
          <AlertTitle>
            {humanize(progress.state)}
            {where && ` · ${where}`}
          </AlertTitle>
          <AlertDescription>
            {progress.workflow_key} v{progress.version} · {progress.steps_run} steps run
            {progress.ending && ` · ended: ${humanize(progress.ending)}`}
          </AlertDescription>
        </Alert>
      )
  }
}
