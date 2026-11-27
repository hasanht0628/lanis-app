import { ChevronRight } from 'lucide-react'
import { Link, useSearchParams } from 'react-router'

import type { ApprovalItem } from '@/api/types'
import { ListSkeleton } from '@/components/common/loading'
import { EmptyState, ErrorState } from '@/components/common/states'
import { StatusBadge } from '@/components/common/status-badge'
import { PageHeader } from '@/components/layout/page-header'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { roleLabel, timeAgo } from '@/lib/format'

import { type ApprovalStatus, useApprovals } from './api'

const TABS: { value: ApprovalStatus; label: string }[] = [
  { value: 'pending', label: 'Waiting' },
  { value: 'approved', label: 'Approved' },
  { value: 'changes_requested', label: 'Changes requested' },
  { value: 'rejected', label: 'Rejected' },
]

export function ApprovalsPage() {
  const [params, setParams] = useSearchParams()
  const status = (params.get('status') as ApprovalStatus | null) ?? 'pending'
  const approvals = useApprovals(status)
  const mine = approvals.data?.filter((a) => a.can_decide).length ?? 0

  return (
    <>
      <PageHeader
        title="Inbox"
        description={
          status === 'pending'
            ? `Decisions the lifecycle is waiting for. ${mine} you can decide.`
            : 'Decided approvals, newest first.'
        }
      />
      <Tabs value={status} onValueChange={(value) => setParams(value === 'pending' ? {} : { status: value })}>
        <TabsList className="mb-4">
          {TABS.map((t) => (
            <TabsTrigger key={t.value} value={t.value}>
              {t.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      {approvals.isPending && <ListSkeleton />}
      {approvals.isError && <ErrorState error={approvals.error} onRetry={() => approvals.refetch()} />}
      {approvals.data?.length === 0 && (
        <EmptyState title={status === 'pending' ? 'Nothing is waiting for a decision' : 'None yet'} />
      )}
      {approvals.data && approvals.data.length > 0 && (
        <ul className="divide-y rounded-lg border">
          {approvals.data.map((a) => (
            <ApprovalRow key={a.id} approval={a} />
          ))}
        </ul>
      )}
    </>
  )
}

function ApprovalRow({ approval: a }: { approval: ApprovalItem }) {
  const summary = a.summary?.split('\n').slice(1).join(' ')
  return (
    <li>
      <Link
        to={`/approvals/${a.id}`}
        className="hover:bg-accent/50 focus-visible:bg-accent/50 flex items-center gap-4 p-4 outline-none"
      >
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{a.title}</span>
            {a.kind === 'document' && <Badge variant="secondary">Document approval</Badge>}
            {a.status !== 'pending' && <StatusBadge value={a.status} />}
            {a.status === 'pending' &&
              (a.can_decide ? (
                <Badge>You can decide</Badge>
              ) : (
                <Badge variant="outline">Needs {a.approver_roles.map(roleLabel).join(' / ')}</Badge>
              ))}
          </div>
          <p className="text-muted-foreground text-sm">
            <span className="text-foreground font-mono">{a.case_number}</span> · {a.consumer_name} ·{' '}
            {a.client_name}
          </p>
          {a.document ? (
            <p className="text-muted-foreground truncate text-sm">
              {a.document.title} · {a.document.source_type ?? a.document.document_type}
            </p>
          ) : (
            summary && <p className="text-muted-foreground truncate text-sm">{summary}</p>
          )}
        </div>
        <div className="text-muted-foreground hidden shrink-0 text-right text-xs sm:block">
          {a.status === 'pending' ? `Requested ${timeAgo(a.requested_at)}` : `Decided ${timeAgo(a.decided_at)}`}
          {a.reviewer && <div>by {a.reviewer.display_name}</div>}
        </div>
        <ChevronRight className="text-muted-foreground size-4 shrink-0" aria-hidden />
      </Link>
    </li>
  )
}
