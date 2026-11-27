import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/api/client'
import type { Decision } from '@/api/types'
import { REFRESH_MS } from '@/app/query-client'

export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'changes_requested' | 'withdrawn'

export const approvalKeys = {
  all: ['approvals'] as const,
  list: (status: ApprovalStatus) => ['approvals', 'list', status] as const,
  detail: (id: string) => ['approvals', 'detail', id] as const,
}

export function useApprovals(status: ApprovalStatus = 'pending') {
  return useQuery({
    queryKey: approvalKeys.list(status),
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/approvals', { params: { query: { status } } })),
    refetchInterval: status === 'pending' ? REFRESH_MS : false,
  })
}

export function useApproval(id: string) {
  return useQuery({
    queryKey: approvalKeys.detail(id),
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/approvals/{approval_id}', { params: { path: { approval_id: id } } })),
  })
}

export function useDecide(id: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: { decision: Decision; notes: string | null }) =>
      unwrap(
        await api.POST('/api/v1/approvals/{approval_id}/decision', {
          params: { path: { approval_id: id } },
          body,
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: approvalKeys.all })
      void queryClient.invalidateQueries({ queryKey: ['cases'] })
      void queryClient.invalidateQueries({ queryKey: ['attention'] })
    },
  })
}
