import { Link, useSearchParams } from 'react-router'

import type { AgentStats } from '@/api/types'
import { PageLoading } from '@/components/common/loading'
import { ErrorState } from '@/components/common/states'
import { StatTile } from '@/components/common/stat-tile'
import { StatusBadge } from '@/components/common/status-badge'
import { PageHeader } from '@/components/layout/page-header'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useLookups } from '@/hooks/use-lookups'
import {
  agentLabel,
  compactNumber,
  formatDuration,
  formatPercent,
  formatSeconds,
  humanize,
  timeAgo,
} from '@/lib/format'

import { useAgentStats } from './api'
import { ApprovalRates } from './components/approval-rates'
import { RunsByDayChart } from './components/runs-by-day-chart'

const PERIODS = [7, 30, 90]
const ALL = '__all__'

export function StatsPage() {
  const [params, setParams] = useSearchParams()
  const days = Number(params.get('days') ?? 30)
  const version = params.get('version') ? Number(params.get('version')) : undefined
  const stats = useAgentStats({ days, workflow_version: version })
  const lookups = useLookups()

  const set = (key: string, value: string | undefined) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }

  return (
    <>
      <PageHeader
        title="Agent stats"
        description="What ran, what failed, what is waiting for a person, what the work cost, and how often oversight stepped in."
        actions={
          <>
            <Select value={String(days)} onValueChange={(v) => set('days', v === '30' ? undefined : v)}>
              <SelectTrigger className="w-36" aria-label="Period">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {PERIODS.map((p) => (
                  <SelectItem key={p} value={String(p)}>
                    Last {p} days
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select value={version ? String(version) : ALL} onValueChange={(v) => set('version', v === ALL ? undefined : v)}>
              <SelectTrigger className="w-44" aria-label="Workflow version">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL}>All workflow versions</SelectItem>
                {lookups.data?.workflow_versions.map((v) => (
                  <SelectItem key={v} value={String(v)}>
                    Workflow v{v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </>
        }
      />
      {stats.isPending && <PageLoading />}
      {stats.isError && <ErrorState error={stats.error} onRetry={() => stats.refetch()} />}
      {stats.data && <StatsBody stats={stats.data} />}
    </>
  )
}

function StatsBody({ stats: s }: { stats: AgentStats }) {
  const runs = s.runs_by_agent.reduce(
    (acc, a) => ({ runs: acc.runs + a.runs, completed: acc.completed + a.completed, failed: acc.failed + a.failed }),
    { runs: 0, completed: 0, failed: 0 },
  )
  const decided = s.approvals.reduce((n, a) => n + a.decided, 0)
  const approved = s.approvals.reduce((n, a) => n + a.approved, 0)
  const waiting = s.waiting.approvals + s.waiting.escalations

  return (
    <div className="space-y-6">
      {s.workflow_version && (
        <p className="text-muted-foreground text-sm">
          Showing workflow v{s.workflow_version} only: lifecycle agents, steps, approvals and interventions on its cases.
          Intake runs belong to no workflow version and are left out.
        </p>
      )}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        <StatTile label="Agent runs" value={runs.runs.toLocaleString()} detail={`${runs.completed.toLocaleString()} completed`} />
        <StatTile label="Failed runs" value={runs.failed.toLocaleString()} detail={formatPercent(runs.runs ? runs.failed / runs.runs : null, 1)} />
        <StatTile label="Waiting for a person" value={waiting} detail={`${s.waiting.approvals} approvals · ${s.waiting.escalations} escalated`} />
        <StatTile label="Approval rate" value={formatPercent(decided ? approved / decided : null)} detail={`${approved} of ${decided} decisions`} />
        <StatTile label="Interventions" value={s.oversight.interventions} detail={`${formatPercent(s.oversight.intervention_rate, 1)} of ${s.oversight.steps_run} steps`} />
        <StatTile label="Model tokens" value={compactNumber(s.cost.tokens.input_tokens + s.cost.tokens.output_tokens)} detail={`${compactNumber(s.cost.tokens.input_tokens)} in · ${compactNumber(s.cost.tokens.output_tokens)} out`} />
        <StatTile label="People's time" value={formatSeconds(s.cost.active_review_seconds)} detail={`active review · ${formatSeconds(s.cost.approval_wait_seconds)} waiting`} />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Agent runs per day</CardTitle>
          <CardDescription>Every agent run, by the day it started (UTC).</CardDescription>
        </CardHeader>
        <CardContent>
          <RunsByDayChart days={s.runs_by_day} />
        </CardContent>
      </Card>

      <div className="grid items-start gap-6 xl:grid-cols-[3fr_2fr]">
        <Card>
          <CardHeader>
            <CardTitle>Approval rate by step</CardTitle>
            <CardDescription>
              Of the times the automation stopped to ask a person, the share they approved as it was. Consistently
              high over many decisions suggests the step may not need a person; lower means people still catch things.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <ApprovalRates approvals={s.approvals} />
          </CardContent>
        </Card>

        <div className="space-y-6">
          <Card>
            <CardHeader>
              <CardTitle>Waiting for a person now</CardTitle>
            </CardHeader>
            <CardContent>
              <ul className="space-y-3 text-sm">
                <WaitingRow label="Approvals" count={s.waiting.approvals} since={s.waiting.oldest_approval_at} to="/" />
                <WaitingRow label="Escalated cases" count={s.waiting.escalations} since={s.waiting.oldest_escalation_at} to="/attention" />
                <WaitingRow label="Documents in review" count={s.waiting.documents_in_review} />
                <WaitingRow label="Agent runs in progress" count={s.waiting.agent_runs_in_progress} />
                <li>
                  <div className="flex justify-between">
                    <span>Active holds</span>
                    <span className="font-semibold tabular-nums">{s.waiting.active_holds}</span>
                  </div>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {Object.entries(s.waiting.holds_by_type).map(([type, n]) => (
                      <Link key={type} to={`/cases?hold=${type}`}>
                        <Badge variant="outline">
                          {humanize(type)} · {n}
                        </Badge>
                      </Link>
                    ))}
                  </div>
                </li>
              </ul>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Oversight stepping in</CardTitle>
              <CardDescription>
                Times a person changed what the automation would have done: {s.oversight.interventions} interventions,{' '}
                {s.oversight.decisions} approval decisions, {s.oversight.steps_run} lifecycle steps run.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <ul className="divide-y text-sm">
                {Object.entries(s.oversight.by_type).map(([label, n]) => (
                  <li key={label} className="flex justify-between py-2">
                    <span>{label}</span>
                    <span className="font-semibold tabular-nums">{n}</span>
                  </li>
                ))}
              </ul>
            </CardContent>
          </Card>
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>What ran, by agent</CardTitle>
          <CardDescription>Each prompt version separately, so a change shows up as its own row.</CardDescription>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Agent</TableHead>
                <TableHead className="text-right">Runs</TableHead>
                <TableHead className="text-right">Completed</TableHead>
                <TableHead className="text-right">Failed</TableHead>
                <TableHead className="text-right">Success</TableHead>
                <TableHead className="text-right">Median time</TableHead>
                <TableHead className="text-right">Tokens in / out</TableHead>
                <TableHead className="text-right">Tokens on failed runs</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {s.runs_by_agent.map((a) => (
                <TableRow key={`${a.agent}-${a.version}`}>
                  <TableCell>
                    <Link className="hover:underline" to={`/agents?agent=${a.agent}`}>
                      {agentLabel(a.agent)}
                    </Link>{' '}
                    <span className="text-muted-foreground">v{a.version}</span>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{a.runs}</TableCell>
                  <TableCell className="text-right tabular-nums">{a.completed}</TableCell>
                  <TableCell className="text-right tabular-nums">{a.failed}</TableCell>
                  <TableCell className="text-right tabular-nums">{formatPercent(a.success_rate, 1)}</TableCell>
                  <TableCell className="text-right tabular-nums">{formatDuration(a.median_duration_ms)}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {a.tokens.input_tokens.toLocaleString()} / {a.tokens.output_tokens.toLocaleString()}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {(a.failed_run_tokens.input_tokens + a.failed_run_tokens.output_tokens).toLocaleString()}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Lifecycle steps</CardTitle>
          <CardDescription>Every step the case lifecycles ran in this period, and how each one came out.</CardDescription>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Step</TableHead>
                <TableHead>Kind</TableHead>
                <TableHead className="text-right">Runs</TableHead>
                <TableHead>Outcomes</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {s.steps.map((step) => (
                <TableRow key={`${step.stage}-${step.step}`}>
                  <TableCell>
                    <div>{humanize(step.step)}</div>
                    <div className="text-muted-foreground text-xs">{humanize(step.stage)}</div>
                  </TableCell>
                  <TableCell className="text-muted-foreground text-sm">{humanize(step.kind)}</TableCell>
                  <TableCell className="text-right tabular-nums">{step.runs}</TableCell>
                  <TableCell>
                    <div className="flex flex-wrap gap-1">
                      {Object.entries(step.outcomes).map(([outcome, n]) => (
                        <span key={outcome} className="inline-flex items-center gap-1">
                          <StatusBadge value={outcome} />
                          <span className="text-muted-foreground text-xs tabular-nums">×{n}</span>
                        </span>
                      ))}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>What the work cost</CardTitle>
          <CardDescription>
            Model tokens (failed runs included) and people's time. No money figures yet: there is no model price list or
            hourly rate, and "cost per accepted outcome" waits until an accepted outcome is defined.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-4 text-sm sm:grid-cols-2 lg:grid-cols-4">
            <Figure label="Input tokens" value={s.cost.tokens.input_tokens.toLocaleString()} />
            <Figure label="Output tokens" value={s.cost.tokens.output_tokens.toLocaleString()} />
            <Figure
              label="Tokens on failed runs"
              value={(s.cost.failed_run_tokens.input_tokens + s.cost.failed_run_tokens.output_tokens).toLocaleString()}
            />
            <Figure label="Model requests" value={s.cost.tokens.requests.toLocaleString()} />
            <Figure label="Active review time" value={formatSeconds(s.cost.active_review_seconds)} note="measured while an approval was open and visible" />
            <Figure label="Approval wait time" value={formatSeconds(s.cost.approval_wait_seconds)} note="from request to decision" />
          </dl>
        </CardContent>
      </Card>
    </div>
  )
}

function WaitingRow({ label, count, since, to }: { label: string; count: number; since?: string | null; to?: string }) {
  const text = (
    <div className="flex justify-between">
      <span>{label}</span>
      <span>
        <span className="font-semibold tabular-nums">{count}</span>
        {since && count > 0 && <span className="text-muted-foreground ml-2 text-xs">oldest {timeAgo(since)}</span>}
      </span>
    </div>
  )
  return <li>{to ? <Link to={to} className="hover:underline">{text}</Link> : text}</li>
}

function Figure({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="text-lg font-semibold">{value}</dd>
      {note && <dd className="text-muted-foreground text-xs">{note}</dd>}
    </div>
  )
}
