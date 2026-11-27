import { keepPreviousData, useQuery } from '@tanstack/react-query'

import { api, unwrap } from '@/api/client'
import { REFRESH_MS } from '@/app/query-client'

export type RunFilters = { agent?: string; status?: string; case_id?: string; limit?: number }

export function useAgentRuns(filters: RunFilters) {
  return useQuery({
    queryKey: ['agent-runs', filters],
    queryFn: async () => unwrap(await api.GET('/api/v1/agent-runs', { params: { query: filters } })),
    placeholderData: keepPreviousData,
    refetchInterval: REFRESH_MS,
  })
}

export function useAgentRun(id: string | null) {
  return useQuery({
    queryKey: ['agent-runs', 'detail', id],
    enabled: id !== null,
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/agent-runs/{run_id}', { params: { path: { run_id: id! } } })),
  })
}

export function useAgentDefinitions() {
  return useQuery({
    queryKey: ['agents'],
    queryFn: async () => unwrap(await api.GET('/api/v1/agents')),
    staleTime: 60_000,
  })
}
