import { ArrowLeft } from 'lucide-react'
import { Link, useParams } from 'react-router'

import type { CaseDetail } from '@/api/types'
import { KeyValues } from '@/components/common/key-values'
import { PageLoading } from '@/components/common/loading'
import { ErrorState } from '@/components/common/states'
import { StatusBadge } from '@/components/common/status-badge'
import { DocumentsList } from '@/components/domain/documents-list'
import { HoldsList } from '@/components/domain/holds-list'
import { PageHeader } from '@/components/layout/page-header'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { labelFor, useLookups } from '@/hooks/use-lookups'
import { formatDate, formatDateTime, formatMoney, humanize } from '@/lib/format'

import { useCase, useCaseEvents, useCaseProgress } from './api'
import { ReleaseHoldButton, ReportEventButton, ResumeButton } from './components/case-actions'
import { EventsList } from './components/events-list'
import { LifecycleSteps } from './components/lifecycle-steps'
import { ProgressBanner } from './components/progress-banner'

export function CaseDetailPage() {
  const { caseId = '' } = useParams()
  const detail = useCase(caseId)
  const progress = useCaseProgress(caseId)
  const lookups = useLookups()

  if (detail.isPending) return <PageLoading />
  if (detail.isError) return <ErrorState error={detail.error} onRetry={() => detail.refetch()} />
  const c = detail.data
  const plan = c.plans[0]
  const activeHolds = c.holds.filter((h) => h.status === 'active').length

  return (
    <>
      <Button asChild variant="ghost" size="sm" className="mb-2 -ml-2">
        <Link to="/cases">
          <ArrowLeft className="size-4" /> Cases
        </Link>
      </Button>
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-3">
            <span className="font-mono">{c.case_number}</span>
            <StatusBadge value={c.status} />
          </span>
        }
        description={`${c.consumer.name} · ${c.client_name} · ${labelFor(lookups.data?.stages, c.lifecycle_stage)}`}
        actions={
          <>
            <ReportEventButton caseDetail={c} />
            <ResumeButton caseDetail={c} />
          </>
        }
      />

      <div className="mb-6">
        <ProgressBanner progress={progress.data} />
      </div>

      <Tabs defaultValue="lifecycle">
        <TabsList className="mb-4 flex-wrap">
          <TabsTrigger value="lifecycle">Lifecycle</TabsTrigger>
          <TabsTrigger value="details">Details</TabsTrigger>
          <TabsTrigger value="holds">
            Holds {activeHolds > 0 && <Badge className="ml-1">{activeHolds}</Badge>}
          </TabsTrigger>
          <TabsTrigger value="documents">Documents ({c.documents.length})</TabsTrigger>
          <TabsTrigger value="history">History</TabsTrigger>
        </TabsList>

        <TabsContent value="lifecycle">
          <Card>
            <CardHeader>
              <CardTitle>Lifecycle</CardTitle>
              <CardDescription>
                {plan
                  ? `${plan.workflow_key} v${plan.workflow_version} · ${humanize(plan.status)} · started ${formatDateTime(plan.created_at)}`
                  : 'The lifecycle has not started for this case.'}
              </CardDescription>
            </CardHeader>
            <CardContent>{plan && <LifecycleSteps plan={plan} />}</CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="details">
          <CaseRecords c={c} />
        </TabsContent>

        <TabsContent value="holds">
          <Card>
            <CardHeader>
              <CardTitle>Holds</CardTitle>
              <CardDescription>What each hold blocks. Active holds stop the steps that need those capabilities.</CardDescription>
            </CardHeader>
            <CardContent>
              <HoldsList holds={c.holds} action={(h) => <ReleaseHoldButton caseId={c.id} hold={h} />} />
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="documents">
          <Card>
            <CardHeader>
              <CardTitle>Documents</CardTitle>
              <CardDescription>Generated from attorney-approved templates. Files open in a new tab.</CardDescription>
            </CardHeader>
            <CardContent>
              <DocumentsList documents={c.documents} />
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="history">
          <CaseHistory caseId={c.id} />
        </TabsContent>
      </Tabs>
    </>
  )
}

function CaseRecords({ c }: { c: CaseDetail }) {
  const address = c.consumer.addresses[0] as Record<string, string> | undefined
  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <Card>
        <CardHeader>
          <CardTitle>Consumer</CardTitle>
          <CardDescription>SSNs are never shown.</CardDescription>
        </CardHeader>
        <CardContent>
          <KeyValues
            items={[
              ['Name', c.consumer.name],
              ['Date of birth', formatDate(c.consumer.dob)],
              ['Address', address ? [address.line1, address.line2, `${address.city ?? ''}, ${address.state ?? ''} ${address.zip ?? ''}`].filter(Boolean).join(', ') : '—'],
              ['Phones', c.consumer.phones.join(', ') || '—'],
              ['Emails', c.consumer.emails.join(', ') || '—'],
              ['Identity review', humanize(c.consumer.identity_review_status)],
            ]}
          />
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>Account</CardTitle>
        </CardHeader>
        <CardContent>
          <KeyValues
            items={[
              ['Creditor', c.account.creditor],
              ['Product', humanize(c.account.product)],
              ['Charge-off date', formatDate(c.account.charge_off_date)],
              ['Opening balance', formatMoney(c.account.opening_balance)],
              ['Current balance', formatMoney(c.account.current_balance)],
              ['Client reference', <span key="r" className="font-mono">{c.account.client_reference ?? '—'}</span>],
              ['Data quality', humanize(c.account.data_quality_status)],
              ['Opened', formatDateTime(c.opened_at)],
              ['Closed', c.closed_at ? `${formatDateTime(c.closed_at)} (${humanize(c.closure_reason)})` : '—'],
            ]}
          />
        </CardContent>
      </Card>
      {c.deadlines.length > 0 && (
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>Deadlines</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="divide-y rounded-md border">
              {c.deadlines.map((d) => (
                <li key={d.id} className="flex flex-wrap items-center gap-3 p-3 text-sm">
                  <span className="font-medium">{humanize(d.deadline_type)}</span>
                  <span className="text-muted-foreground">{formatDateTime(d.due_at)}</span>
                  <span className="text-muted-foreground font-mono text-xs">{d.rule}</span>
                  <span className="flex-1" />
                  <StatusBadge value={d.status} />
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  )
}

function CaseHistory({ caseId }: { caseId: string }) {
  const events = useCaseEvents(caseId)
  if (events.isPending) return <PageLoading />
  if (events.isError) return <ErrorState error={events.error} onRetry={() => events.refetch()} />
  return <EventsList events={events.data} />
}
