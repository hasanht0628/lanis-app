import { useCallback, useEffect, useRef } from 'react'

import { tokenStore } from '@/auth/token-store'

/**
 * Active review time for one approval: time the page is open AND visible (a background tab
 * does not count). Reported to the API when the person decides, leaves the page, or closes the
 * tab (keepalive request), one report per viewing. Feeds "people's time" on the stats page.
 */
export function useReviewTimer(approvalId: string, enabled: boolean): () => void {
  const activeMs = useRef(0)
  const visibleSince = useRef<number | null>(null)
  const sent = useRef(false)

  const flush = useCallback(() => {
    if (!enabled || sent.current) return
    if (visibleSince.current !== null) {
      activeMs.current += performance.now() - visibleSince.current
      visibleSince.current = null
    }
    const seconds = Math.round(activeMs.current / 1000)
    sent.current = true
    if (seconds < 1) return
    const token = tokenStore.get()
    void fetch(`/api/v1/approvals/${approvalId}/review-time`, {
      method: 'POST',
      keepalive: true, // survives the tab closing
      headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: JSON.stringify({ active_seconds: seconds }),
    }).catch(() => undefined) // best effort: never block the reviewer
  }, [approvalId, enabled])

  useEffect(() => {
    if (!enabled) return
    activeMs.current = 0
    sent.current = false
    visibleSince.current = document.visibilityState === 'visible' ? performance.now() : null
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        visibleSince.current ??= performance.now()
      } else if (visibleSince.current !== null) {
        activeMs.current += performance.now() - visibleSince.current
        visibleSince.current = null
      }
    }
    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('pagehide', flush)
    return () => {
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('pagehide', flush)
      flush()
    }
  }, [enabled, flush])

  return flush
}
