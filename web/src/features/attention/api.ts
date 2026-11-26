import { useQuery } from '@tanstack/react-query'

import { api, unwrap } from '@/api/client'
import { REFRESH_MS } from '@/app/query-client'

export function useAttention() {
  return useQuery({
    queryKey: ['attention'],
    queryFn: async () => unwrap(await api.GET('/api/v1/attention')),
    refetchInterval: REFRESH_MS,
  })
}
