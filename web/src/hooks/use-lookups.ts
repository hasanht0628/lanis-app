import { useQuery } from '@tanstack/react-query'

import { api, unwrap } from '@/api/client'
import { humanize } from '@/lib/format'

/** Filter values (clients, statuses, stages, hold types, agents) - rarely change. */
export function useLookups() {
  return useQuery({
    queryKey: ['lookups'],
    queryFn: async () => unwrap(await api.GET('/api/v1/lookups')),
    staleTime: 10 * 60_000,
  })
}

/** The label for a code from a lookup list, else the code made readable. */
export function labelFor(choices: { value: string; label: string }[] | undefined, value: string) {
  return choices?.find((c) => c.value === value)?.label ?? humanize(value)
}
