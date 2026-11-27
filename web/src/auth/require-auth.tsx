import { Navigate, Outlet, useLocation } from 'react-router'

import { PageLoading } from '@/components/common/loading'

import { useAuth } from './use-auth'

/** Routes inside this need a signed-in staff member; otherwise go to sign-in and come back. */
export function RequireAuth() {
  const { user, loading } = useAuth()
  const location = useLocation()
  if (loading) return <PageLoading />
  if (!user) {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />
  }
  return <Outlet />
}
