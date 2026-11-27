/**
 * Where the bearer token lives in the browser. sessionStorage: it is gone when the tab closes
 * and is not shared with other tabs. Listeners are told when it changes (sign-in / sign-out /
 * an expired session detected by the API client).
 */
const KEY = 'lanis.token'

type Listener = (token: string | null) => void
const listeners = new Set<Listener>()

function read(): string | null {
  try {
    return sessionStorage.getItem(KEY)
  } catch {
    return null
  }
}

let current: string | null = read()

function set(token: string | null): void {
  current = token
  try {
    if (token) sessionStorage.setItem(KEY, token)
    else sessionStorage.removeItem(KEY)
  } catch {
    // storage unavailable (private mode): keep the token in memory only
  }
  listeners.forEach((listener) => listener(token))
}

export const tokenStore = {
  get: (): string | null => current,
  set: (token: string): void => set(token),
  clear: (): void => set(null),
  subscribe(listener: Listener): () => void {
    listeners.add(listener)
    return () => listeners.delete(listener)
  },
}
