/**
 * Typed client for the staff API (`/api/v1`). Types come from the API's OpenAPI schema
 * (`make web-types`), so a backend change that breaks the UI fails `npm run typecheck`.
 *
 * Every request carries the signed-in user's bearer token. A 401 means the session is over:
 * the token is cleared and the app returns to the sign-in page.
 */
import createClient, { type Middleware } from 'openapi-fetch'

import { tokenStore } from '@/auth/token-store'

import { ApiError } from './errors'
import type { paths } from './schema'

const auth: Middleware = {
  onRequest({ request }) {
    const token = tokenStore.get()
    if (token) request.headers.set('Authorization', `Bearer ${token}`)
    return request
  },
  onResponse({ response }) {
    if (response.status === 401 && tokenStore.get()) tokenStore.clear()
    return response
  },
}

export const api = createClient<paths>({ baseUrl: '' })
api.use(auth)

/** Unwrap an openapi-fetch result: the data, or throw an ApiError with the API's message. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || !result.response.ok) {
    throw ApiError.from(result.response.status, result.error)
  }
  return result.data as T
}

/** Download a protected file (e.g. a notice PDF) with the token and open it in a new tab. */
export async function openProtectedFile(path: string): Promise<void> {
  const token = tokenStore.get()
  const response = await fetch(path, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
  if (!response.ok) throw ApiError.from(response.status, await response.json().catch(() => null))
  const url = URL.createObjectURL(await response.blob())
  window.open(url, '_blank', 'noopener')
  // Give the new tab time to load the blob before releasing it.
  setTimeout(() => URL.revokeObjectURL(url), 60_000)
}
