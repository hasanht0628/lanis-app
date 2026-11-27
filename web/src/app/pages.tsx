/** Each screen is its own chunk: the first load only ships what the first screen needs. */
import { lazy } from 'react'

export const ApprovalsPage = lazy(() =>
  import('@/features/approvals/approvals-page').then((m) => ({ default: m.ApprovalsPage })),
)
export const ApprovalDetailPage = lazy(() =>
  import('@/features/approvals/approval-detail-page').then((m) => ({ default: m.ApprovalDetailPage })),
)
export const CasesPage = lazy(() =>
  import('@/features/cases/cases-page').then((m) => ({ default: m.CasesPage })),
)
export const CaseDetailPage = lazy(() =>
  import('@/features/cases/case-detail-page').then((m) => ({ default: m.CaseDetailPage })),
)
export const AgentActivityPage = lazy(() =>
  import('@/features/agents/agent-activity-page').then((m) => ({ default: m.AgentActivityPage })),
)
export const AttentionPage = lazy(() =>
  import('@/features/attention/attention-page').then((m) => ({ default: m.AttentionPage })),
)
export const StatsPage = lazy(() =>
  import('@/features/stats/stats-page').then((m) => ({ default: m.StatsPage })),
)
