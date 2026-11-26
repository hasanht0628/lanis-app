import { AlertTriangle, Bot, ChevronRight } from 'lucide-react'
import { Link } from 'react-router'

import type { AttentionItem } from '@/api/types'
import { ListSkeleton } from '@/components/common/loading'
import { EmptyState, ErrorState } from '@/components/common/states'
import { PageHeader } from '@/components/layout/page-header'
import { Badge } from '@/components/ui/badge'
import { humanize, timeAgo } from '@/lib/format'

import { useAttention } from './api'

export function AttentionPage() {
  const attention = useAttention()
  return (
    <>
      <PageHeader
        title="Needs attention"
        description="Cases the lifecycle could not continue on its own, and agent runs that failed. Oldest first."
      />
      {attention.isPending && <ListSkeleton />}
      {attention.isError && <ErrorState error={attention.error} onRetry={() => attention.refetch()} />}
      {attention.data?.length === 0 && <EmptyState title="Nothing needs attention" />}
      {attention.data && attention.data.length > 0 && (
        <ul className="divide-y rounded-lg border">
          {attention.data.map((item) => (
            <AttentionRow key={item.task_id ?? item.run_id} item={item} />
          ))}
        </ul>
      )}
    </>
  )
}

function AttentionRow({ item }: { item: AttentionItem }) {
  const escalation = item.kind === 'escalation'
  const to = escalation || !item.run_id ? `/cases/${item.case_id}` : `/agents?run=${item.run_id}`
  const Icon = escalation ? AlertTriangle : Bot
  return (
    <li>
      <Link to={to} className="hover:bg-accent/50 flex items-center gap-4 p-4">
        <Icon className={escalation ? 'size-5 text-red-600' : 'text-muted-foreground size-5'} aria-hidden />
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={escalation ? 'destructive' : 'secondary'}>
              {escalation ? 'Escalated' : 'Agent run failed'}
            </Badge>
            {item.case_number && <span className="font-mono text-sm">{item.case_number}</span>}
            {item.client_name && <span className="text-muted-foreground text-sm">{item.client_name}</span>}
            {item.stage && <span className="text-muted-foreground text-sm">· {humanize(item.stage)}</span>}
          </div>
          <p className="text-sm">{item.reason}</p>
        </div>
        <span className="text-muted-foreground hidden shrink-0 text-xs sm:block">{timeAgo(item.since)}</span>
        <ChevronRight className="text-muted-foreground size-4 shrink-0" aria-hidden />
      </Link>
    </li>
  )
}
