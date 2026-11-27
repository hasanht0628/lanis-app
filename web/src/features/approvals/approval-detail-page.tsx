import { ArrowLeft } from 'lucide-react'
import { Link, useParams } from 'react-router'

import { KeyValues } from '@/components/common/key-values'
import { PageLoading } from '@/components/common/loading'
import { ErrorState } from '@/components/common/states'
import { StatusBadge } from '@/components/common/status-badge'
import { ChecklistView } from '@/components/domain/checklist-view'
import { DocumentsList } from '@/components/domain/documents-list'
import { HoldsList } from '@/components/domain/holds-list'
import { PageHeader } from '@/components/layout/page-header'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { formatDate, formatDateTime, formatMoney, humanize } from '@/lib/format'

import { useApproval } from './api'
import { useReviewTimer } from './use-review-timer'
import { DecisionPanel } from './components/decision-panel'

export function ApprovalDetailPage() {
  const { approvalId = '' } = useParams()
  const approval = useApproval(approvalId)
  const flushReviewTime = useReviewTimer(approvalId, approval.data?.status === 'pending')

  if (approval.isPending) return <PageLoading />
  if (approval.isError) return <ErrorState error={approval.error} onRetry={() => approval.refetch()} />
  const a = approval.data

  return (
    <>
      <Button asChild variant="ghost" size="sm" className="mb-2 -ml-2">
        <Link to="/">
          <ArrowLeft className="size-4" /> Inbox
        </Link>
      </Button>
      <PageHeader
        title={a.title}
        description={
          <span>
            <Link to={`/cases/${a.case_id}`} className="text-foreground font-mono underline-offset-4 hover:underline">
              {a.case_number}
            </Link>{' '}
            · {a.consumer_name} · {a.client_name} · requested {formatDateTime(a.requested_at)}
          </span>
        }
        actions={<StatusBadge value={a.status} />}
      />

      <div className="grid gap-6 lg:grid-cols-[1fr_22rem]">
        <div className="min-w-0 space-y-6">
          {a.kind === 'document' && a.document && (
            <Card>
              <CardHeader>
                <CardTitle>Document to approve</CardTitle>
                <CardDescription>
                  Your decision applies to this exact PDF only (sha256{' '}
                  <span className="font-mono">{a.document_sha256?.slice(0, 12)}</span>). If it is
                  rebuilt, it needs a new approval.
                </CardDescription>
              </CardHeader>
              <CardContent>
                <DocumentsList documents={[a.document]} />
              </CardContent>
            </Card>
          )}
          <Card>
            <CardHeader>
              <CardTitle>Case at a glance</CardTitle>
            </CardHeader>
            <CardContent>
              <KeyValues
                items={[
                  ['Creditor', a.case.creditor],
                  ['Current balance', formatMoney(a.case.current_balance)],
                  ['Charge-off date', formatDate(a.case.charge_off_date)],
                  ['Product', humanize(a.case.product)],
                  ['Case status', <StatusBadge key="s" value={a.case.status} />],
                  ['Lifecycle stage', humanize(a.case.lifecycle_stage)],
                  ['Rule', <span key="r" className="font-mono text-xs">{a.rule ?? '—'}</span>],
                ]}
              />
            </CardContent>
          </Card>

          {a.checklist && (
            <Card>
              <CardHeader>
                <CardTitle>What the agent found</CardTitle>
              </CardHeader>
              <CardContent>
                <ChecklistView checklist={a.checklist} />
              </CardContent>
            </Card>
          )}

          <Card>
            <CardHeader>
              <CardTitle>Holds</CardTitle>
            </CardHeader>
            <CardContent>
              <HoldsList holds={a.holds} />
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Documents</CardTitle>
            </CardHeader>
            <CardContent>
              <DocumentsList documents={a.documents} />
            </CardContent>
          </Card>
        </div>

        <aside className="lg:sticky lg:top-6 lg:self-start">
          <DecisionPanel approval={a} onBeforeDecide={flushReviewTime} />
        </aside>
      </div>
    </>
  )
}
