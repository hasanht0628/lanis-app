import { QueryClient } from '@tanstack/react-query'

import { ApiError } from '@/api/errors'

/** Live screens poll at this interval (push updates can replace polling later). */
export const REFRESH_MS = 5_000

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 2_000,
      refetchOnWindowFocus: true,
      // Retry network blips, never auth / permission / validation errors.
      retry: (count, error) =>
        count < 2 && !(error instanceof ApiError && error.status >= 400 && error.status < 500),
    },
  },
})
