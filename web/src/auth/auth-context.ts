import { createContext } from 'react'

import type { Me } from '@/api/types'

export type AuthState = {
  user: Me | null
  loading: boolean
  signInAsDevUser: (email: string) => Promise<void>
  signOut: () => void
  hasRole: (...roles: string[]) => boolean
}

export const AuthContext = createContext<AuthState | null>(null)
