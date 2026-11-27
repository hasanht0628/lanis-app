import { Link } from 'react-router'

import { KeyValues } from '@/components/common/key-values'
import { PageLoading } from '@/components/common/loading'
import { ErrorState } from '@/components/common/states'
import { StatusBadge } from '@/components/common/status-badge'
import { ChecklistView } from '@/components/domain/checklist-view'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import { agentLabel, formatDateTime, formatDuration, humanize, tokens } from '@/lib/format'

import { useAgentRun } from '../api'
import { FactsView } from './facts-view'

/** One agent run: what it was allowed to do, what it returned, and what it cost. */
export function RunDetailSheet({ runId, onClose }: { runId: string | null; onClose: () => void }) {
  const run = useAgentRun(runId)
  return (
    <Sheet open={runId !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="w-full sm:max-w-2xl">
        <SheetHeader>
          <SheetTitle>{run.data ? agentLabel(run.data.agent) : 'Agent run'}</SheetTitle>
          <SheetDescription>{run.data?.role_description}</SheetDescription>
        </SheetHeader>
        <ScrollArea className="h-[calc(100svh-8rem)] px-4">
          {run.isPending && <PageLoading />}
          {run.isError && <ErrorState error={run.error} />}
          {run.data && (
            <div className="space-y-6 pb-8">
              <KeyValues
                items={[
                  ['Status', <StatusBadge key="s" value={run.data.status} />],
                  ['Result', run.data.error_code ? <Badge key="e" variant="destructive">{run.data.error_code}</Badge> : <StatusBadge key="o" value={run.data.outcome} />],
                  ['Case', run.data.case_id ? <Link key="c" className="font-mono underline-offset-4 hover:underline" to={`/cases/${run.data.case_id}`}>{run.data.case_number}</Link> : '—'],
                  ['Lifecycle step', humanize(run.data.step)],
                  ['Prompt version', `v${run.data.agent_version}`],
                  ['Model', run.data.model ? `${String(run.data.model.model ?? '')} (${String(run.data.model.effort ?? '')})` : '—'],
                  ['Tokens', tokens(run.data.usage)],
                  ['Started', formatDateTime(run.data.started_at)],
                  ['Took', formatDuration(run.data.duration_ms)],
                  ['May use', run.data.allowed_capabilities.map(humanize).join(', ') || '—'],
                  ['Workflow', <span key="w" className="font-mono text-xs break-all">{run.data.temporal_workflow_id ?? '—'}</span>],
                ]}
              />
              {run.data.checklist && (
                <section>
                  <h3 className="mb-2 text-sm font-semibold">Checklist it returned</h3>
                  <ChecklistView checklist={run.data.checklist} />
                </section>
              )}
              {run.data.facts && (
                <section>
                  <h3 className="mb-2 text-sm font-semibold">Facts it extracted (each cited to a note line)</h3>
                  <FactsView facts={run.data.facts} />
                </section>
              )}
            </div>
          )}
        </ScrollArea>
      </SheetContent>
    </Sheet>
  )
}
