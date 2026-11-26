import { Link, useSearchParams } from 'react-router'

import type { AgentRun } from '@/api/types'
import { ListSkeleton } from '@/components/common/loading'
import { EmptyState, ErrorState } from '@/components/common/states'
import { StatusBadge } from '@/components/common/status-badge'
import { PageHeader } from '@/components/layout/page-header'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useLookups } from '@/hooks/use-lookups'
import { agentLabel, formatDuration, humanize, timeAgo, tokens } from '@/lib/format'

import { useAgentDefinitions, useAgentRuns } from './api'
import { RunDetailSheet } from './components/run-detail-sheet'

const ALL = '__all__'
const STATUSES = ['running', 'completed', 'failed', 'queued', 'waiting', 'cancelled']

export function AgentActivityPage() {
  const [params, setParams] = useSearchParams()
  const agent = params.get('agent') ?? undefined
  const status = params.get('status') ?? undefined
  const selected = params.get('run')
  const runs = useAgentRuns({ agent, status, limit: 100 })
  const lookups = useLookups()

  const set = (key: string, value: string | undefined) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: key === 'run' ? false : true })
  }

  return (
    <>
      <PageHeader
        title="Agent activity"
        description="Every agent run: which agent, for which case, what it returned, the model and tokens it used. Agents only read and propose; people and firm rules decide."
      />
      <div className="mb-4 flex flex-wrap gap-2">
        <Select value={agent ?? ALL} onValueChange={(v) => set('agent', v === ALL ? undefined : v)}>
          <SelectTrigger className="w-60" aria-label="Agent">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All agents</SelectItem>
            {lookups.data?.agents.map((a) => (
              <SelectItem key={a} value={a}>
                {agentLabel(a)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={status ?? ALL} onValueChange={(v) => set('status', v === ALL ? undefined : v)}>
          <SelectTrigger className="w-44" aria-label="Status">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All statuses</SelectItem>
            {STATUSES.map((s) => (
              <SelectItem key={s} value={s}>
                {humanize(s)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {runs.isPending && <ListSkeleton rows={8} />}
      {runs.isError && <ErrorState error={runs.error} onRetry={() => runs.refetch()} />}
      {runs.data?.length === 0 && <EmptyState title="No agent runs yet" />}
      {runs.data && runs.data.length > 0 && (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Agent</TableHead>
                <TableHead>Case</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="hidden md:table-cell">Result</TableHead>
                <TableHead className="hidden lg:table-cell">Tokens</TableHead>
                <TableHead className="hidden lg:table-cell">Time</TableHead>
                <TableHead className="text-right">When</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {runs.data.map((run) => (
                <RunRow key={run.id} run={run} onOpen={() => set('run', run.id)} />
              ))}
            </TableBody>
          </Table>
        </div>
      )}

      <AgentVersions />
      <RunDetailSheet runId={selected} onClose={() => set('run', undefined)} />
    </>
  )
}

function RunRow({ run, onOpen }: { run: AgentRun; onOpen: () => void }) {
  return (
    <TableRow className="cursor-pointer" onClick={onOpen}>
      <TableCell>
        <div className="font-medium">{agentLabel(run.agent)}</div>
        <div className="text-muted-foreground text-xs">
          v{run.agent_version}
          {run.step && ` · ${humanize(run.step)}`}
        </div>
      </TableCell>
      <TableCell className="font-mono text-xs">
        {run.case_id ? (
          <Link to={`/cases/${run.case_id}`} onClick={(e) => e.stopPropagation()} className="hover:underline">
            {run.case_number ?? run.case_id.slice(0, 8)}
          </Link>
        ) : (
          '—'
        )}
      </TableCell>
      <TableCell>
        <StatusBadge value={run.status} />
      </TableCell>
      <TableCell className="hidden md:table-cell">
        {run.error_code ? <Badge variant="destructive">{run.error_code}</Badge> : <StatusBadge value={run.outcome} />}
      </TableCell>
      <TableCell className="text-muted-foreground hidden text-xs lg:table-cell">{tokens(run.usage)}</TableCell>
      <TableCell className="text-muted-foreground hidden text-xs lg:table-cell">{formatDuration(run.duration_ms)}</TableCell>
      <TableCell className="text-muted-foreground text-right text-xs">{timeAgo(run.created_at)}</TableCell>
    </TableRow>
  )
}

function AgentVersions() {
  const definitions = useAgentDefinitions()
  if (!definitions.data?.length) return null
  return (
    <Card className="mt-8">
      <CardHeader>
        <CardTitle>Agents and prompt versions</CardTitle>
        <CardDescription>Prompts are versioned in agents/definitions.yaml; each run records the version it used.</CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="divide-y rounded-md border">
          {definitions.data.map((d) => (
            <li key={d.id} className="flex flex-wrap items-center gap-3 p-3 text-sm">
              <span className="font-medium">{agentLabel(d.name)}</span>
              <span className="text-muted-foreground">v{d.version}</span>
              {d.active ? <Badge>Active</Badge> : <Badge variant="outline">Retired</Badge>}
              <span className="text-muted-foreground min-w-0 flex-1 truncate">{d.role_description}</span>
              <span className="text-muted-foreground text-xs">
                {String(d.model_config_.default_model ?? '')} · {String(d.model_config_.default_effort ?? '')}
              </span>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  )
}
