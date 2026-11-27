import { Suspense } from 'react'
import type { ReactNode } from 'react'
import { createBrowserRouter } from 'react-router'

import { LoginPage } from '@/auth/login-page'
import { RequireAuth } from '@/auth/require-auth'
import { PageLoading } from '@/components/common/loading'
import { AppShell } from '@/components/layout/app-shell'

import { NotFoundPage } from './not-found-page'
import {
  AgentActivityPage,
  ApprovalDetailPage,
  ApprovalsPage,
  AttentionPage,
  CaseDetailPage,
  CasesPage,
  StatsPage,
} from './pages'

function page(element: ReactNode) {
  return <Suspense fallback={<PageLoading />}>{element}</Suspense>
}

export const router = createBrowserRouter([
  { path: '/login', element: <LoginPage /> },
  {
    element: <RequireAuth />,
    children: [
      {
        element: <AppShell />,
        children: [
          { index: true, element: page(<ApprovalsPage />) },
          { path: 'approvals/:approvalId', element: page(<ApprovalDetailPage />) },
          { path: 'cases', element: page(<CasesPage />) },
          { path: 'cases/:caseId', element: page(<CaseDetailPage />) },
          { path: 'agents', element: page(<AgentActivityPage />) },
          { path: 'attention', element: page(<AttentionPage />) },
          { path: 'stats', element: page(<StatsPage />) },
          { path: '*', element: <NotFoundPage /> },
        ],
      },
    ],
  },
])
