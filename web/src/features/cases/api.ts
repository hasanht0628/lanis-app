import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/api/client'
import { REFRESH_MS } from '@/app/query-client'

export type CaseFilters = {
  search?: string
  status?: string
  stage?: string
  client_id?: string
  hold?: string
  needs_attention?: boolean
  limit?: number
  offset?: number
}

export const caseKeys = {
  all: ['cases'] as const,
  list: (filters: CaseFilters) => ['cases', 'list', filters] as const,
  detail: (id: string) => ['cases', 'detail', id] as const,
  progress: (id: string) => ['cases', 'progress', id] as const,
  events: (id: string) => ['cases', 'events', id] as const,
}

export function useCases(filters: CaseFilters) {
  return useQuery({
    queryKey: caseKeys.list(filters),
    queryFn: async () => unwrap(await api.GET('/api/v1/cases', { params: { query: filters } })),
    placeholderData: keepPreviousData,
    refetchInterval: REFRESH_MS,
  })
}

export function useCase(id: string) {
  return useQuery({
    queryKey: caseKeys.detail(id),
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/cases/{case_id}', { params: { path: { case_id: id } } })),
    refetchInterval: REFRESH_MS,
  })
}

/** Live state from the running workflow (null when it is not running / no worker). */
export function useCaseProgress(id: string) {
  return useQuery({
    queryKey: caseKeys.progress(id),
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/cases/{case_id}/progress', { params: { path: { case_id: id } } })),
    refetchInterval: REFRESH_MS,
  })
}

export function useCaseEvents(id: string) {
  return useQuery({
    queryKey: caseKeys.events(id),
    queryFn: async () =>
      unwrap(
        await api.GET('/api/v1/cases/{case_id}/events', {
          params: { path: { case_id: id }, query: { limit: 200 } },
        }),
      ),
    refetchInterval: REFRESH_MS,
  })
}

function useCaseAction<T>(action: (body: T) => Promise<unknown>) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: action,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: caseKeys.all })
      void queryClient.invalidateQueries({ queryKey: ['attention'] })
      void queryClient.invalidateQueries({ queryKey: ['approvals'] })
    },
  })
}

export function useReportEvent(id: string) {
  return useCaseAction(async (body: { event_type: string; note: string | null }) =>
    unwrap(await api.POST('/api/v1/cases/{case_id}/events', { params: { path: { case_id: id } }, body })),
  )
}

export function useReleaseHold(id: string) {
  return useCaseAction(async ({ holdId, notes }: { holdId: string; notes: string | null }) =>
    unwrap(
      await api.POST('/api/v1/cases/{case_id}/holds/{hold_id}/release', {
        params: { path: { case_id: id, hold_id: holdId } },
        body: { notes },
      }),
    ),
  )
}

export function useResume(id: string) {
  return useCaseAction(async (body: { target: string; notes: string | null }) =>
    unwrap(await api.POST('/api/v1/cases/{case_id}/resume', { params: { path: { case_id: id } }, body })),
  )
}
