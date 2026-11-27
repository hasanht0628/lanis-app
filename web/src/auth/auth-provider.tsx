/**
 * Who is signed in. The token is the source of truth (token-store); the user comes from
 * GET /api/v1/me, so roles always reflect the database, not what the browser remembers.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'

import { api, unwrap } from '@/api/client'

import { AuthContext, type AuthState } from './auth-context'
import { tokenStore } from './token-store'

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  const [token, setToken] = useState(tokenStore.get())
  useEffect(() => tokenStore.subscribe(setToken), [])

  const me = useQuery({
    queryKey: ['me', token],
    enabled: token !== null,
    queryFn: async () => unwrap(await api.GET('/api/v1/me')),
    staleTime: 5 * 60_000,
  })

  const signInAsDevUser = useCallback(
    async (email: string) => {
      const result = unwrap(await api.POST('/api/v1/auth/dev-login', { body: { email } }))
      queryClient.clear()
      queryClient.setQueryData(['me', result.access_token], result.user)
      tokenStore.set(result.access_token)
    },
    [queryClient],
  )

  const signOut = useCallback(() => {
    tokenStore.clear()
    queryClient.clear()
  }, [queryClient])

  const value = useMemo<AuthState>(() => {
    const user = token ? (me.data ?? null) : null
    return {
      user,
      loading: token !== null && me.isPending,
      signInAsDevUser,
      signOut,
      hasRole: (...roles) => !!user && roles.some((r) => user.roles.includes(r)),
    }
  }, [token, me.data, me.isPending, signInAsDevUser, signOut])

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
