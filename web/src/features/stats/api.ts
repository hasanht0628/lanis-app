import { keepPreviousData, useQuery } from '@tanstack/react-query'

import { api, unwrap } from '@/api/client'

export type StatsFilters = { days: number; workflow_version?: number }

/** Refreshed every 30 s: the numbers move slowly and the query reads the whole period. */
export function useAgentStats(filters: StatsFilters) {
  return useQuery({
    queryKey: ['stats', 'agents', filters],
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/stats/agents', { params: { query: filters } })),
    placeholderData: keepPreviousData,
    refetchInterval: 30_000,
  })
}
