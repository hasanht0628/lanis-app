import { useQuery } from '@tanstack/react-query'
import { Scale } from 'lucide-react'
import { useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router'

import { api, unwrap } from '@/api/client'
import { errorMessage } from '@/api/errors'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { roleLabel } from '@/lib/format'

import { useAuth } from './use-auth'

export function LoginPage() {
  const { user, signInAsDevUser } = useAuth()
  const navigate = useNavigate()
  const from = (useLocation().state as { from?: string } | null)?.from ?? '/'
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState<string | null>(null)

  const config = useQuery({
    queryKey: ['auth-config'],
    queryFn: async () => unwrap(await api.GET('/api/v1/auth/config')),
  })
  const devUsers = useQuery({
    queryKey: ['dev-users'],
    enabled: config.data?.mode === 'dev',
    queryFn: async () => unwrap(await api.GET('/api/v1/auth/dev-users')),
  })

  if (user) return <Navigate to={from} replace />

  async function signIn(email: string) {
    setError(null)
    setPending(email)
    try {
      await signInAsDevUser(email)
      navigate(from, { replace: true })
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setPending(null)
    }
  }

  return (
    <main className="bg-muted/40 flex min-h-svh items-center justify-center p-4">
      <Card className="w-full max-w-md">
        <CardHeader>
          <div className="mb-2 flex items-center gap-2">
            <Scale className="size-5" aria-hidden />
            <span className="font-semibold">Lanis</span>
          </div>
          <CardTitle>Sign in</CardTitle>
          <CardDescription>Firm staff only.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          {error && (
            <Alert variant="destructive">
              <AlertTitle>Could not sign in</AlertTitle>
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          )}
          {config.isPending && <Skeleton className="h-24 w-full" />}
          {config.isError && (
            <Alert variant="destructive">
              <AlertTitle>The API is not reachable</AlertTitle>
              <AlertDescription>Start it with `make api` and reload.</AlertDescription>
            </Alert>
          )}
          {config.data?.mode === 'oidc' && (
            <Alert>
              <AlertTitle>Single sign-on</AlertTitle>
              <AlertDescription>
                Sign-in with the firm's identity provider is not connected in this build yet.
              </AlertDescription>
            </Alert>
          )}
          {config.data?.mode === 'dev' && (
            <>
              <p className="text-muted-foreground text-sm">
                Development sign-in: choose a synthetic user. Not available in production.
              </p>
              <ul className="space-y-2">
                {devUsers.data?.map((u) => (
                  <li key={u.email}>
                    <Button
                      variant="outline"
                      className="h-auto w-full justify-between py-3"
                      disabled={pending !== null}
                      onClick={() => signIn(u.email)}
                    >
                      <span className="text-left">
                        <span className="block font-medium">{u.display_name}</span>
                        <span className="text-muted-foreground block text-xs">{u.email}</span>
                      </span>
                      <span className="flex gap-1">
                        {u.roles.map((r) => (
                          <Badge key={r} variant="secondary">
                            {roleLabel(r)}
                          </Badge>
                        ))}
                      </span>
                    </Button>
                  </li>
                ))}
              </ul>
            </>
          )}
        </CardContent>
      </Card>
    </main>
  )
}
