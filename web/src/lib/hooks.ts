import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { asError, request } from './api'
import type { ApiError } from './api'
import {
  getSyncState,
  isPollingPaused,
  recordSyncSuccess,
  setPollingPaused,
  subscribeSync,
} from './sync'

type ResourceState<T> = {
  key: string | null
  data?: T
  error?: ApiError
  loading: boolean
  slow: boolean
  updatedAt?: Date
}

export function useSyncStatus() {
  const [state, setState] = useState(getSyncState)
  useEffect(() => subscribeSync(() => setState(getSyncState())), [])
  return {
    paused: state.paused,
    lastSyncedAt: state.lastSyncedAt,
    setPaused: setPollingPaused,
    togglePaused: () => setPollingPaused(!isPollingPaused()),
  }
}

export function useResource<T>(path: string | null, poll = true) {
  const [epoch, setEpoch] = useState(0)
  const [state, setState] = useState<ResourceState<T>>({ key: path, loading: !!path, slow: false })
  const refresh = useCallback(() => setEpoch((value) => value + 1), [])
  useEffect(() => {
    if (!path) return
    let live = true
    let controller: AbortController | undefined
    let timer: ReturnType<typeof setTimeout> | undefined
    let slowTimer: ReturnType<typeof setTimeout> | undefined
    let reading = false
    const read = async () => {
      if (!live || reading || document.visibilityState === 'hidden') return
      clearTimeout(timer)
      reading = true
      controller = new AbortController()
      const current = controller
      setState((previous) => ({
        ...(previous.key === path ? previous : { key: path }),
        loading: true,
        slow: false,
      }))
      slowTimer = setTimeout(() => {
        if (live) setState((previous) => ({ ...previous, slow: true }))
      }, 1400)
      try {
        const data = await request<T>(path, { signal: current.signal })
        if (live && !current.signal.aborted) {
          const now = new Date()
          recordSyncSuccess()
          setState({ key: path, data, loading: false, slow: false, updatedAt: now })
        }
      } catch (error) {
        if (live && !current.signal.aborted)
          setState((previous) => ({
            ...previous,
            key: path,
            error: asError(error),
            loading: false,
            slow: false,
          }))
      } finally {
        clearTimeout(slowTimer)
        reading = false
        if (live && String(document.visibilityState) !== 'hidden') {
          if (current.signal.aborted) timer = setTimeout(read, 0)
          else if (poll && !isPollingPaused()) timer = setTimeout(read, 4000)
        }
      }
    }
    const visibility = () => {
      if (document.visibilityState === 'hidden') {
        clearTimeout(timer)
        clearTimeout(slowTimer)
        controller?.abort()
      } else if (!isPollingPaused()) {
        void read()
      }
    }
    const unsubscribeSync = poll
      ? subscribeSync(() => {
          if (!live) return
          if (isPollingPaused()) {
            clearTimeout(timer)
          } else if (!reading && !timer && document.visibilityState !== 'hidden') {
            void read()
          }
        })
      : undefined
    void read()
    document.addEventListener('visibilitychange', visibility)
    return () => {
      live = false
      clearTimeout(timer)
      clearTimeout(slowTimer)
      controller?.abort()
      unsubscribeSync?.()
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [path, epoch, poll])
  return { ...(state.key === path ? state : { key: path, loading: !!path, slow: false }), refresh }
}

export function useMutation() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiError>()
  const controller = useRef<AbortController | null>(null)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      controller.current?.abort()
      controller.current = null
    }
  }, [])
  const run = useCallback(
    async <T>(
      operation: (signal: AbortSignal) => Promise<T>,
      callbacks?: { onSuccess?: (data: T) => void; onError?: (error: ApiError) => void },
    ) => {
      if (controller.current) return
      const current = new AbortController()
      controller.current = current
      setBusy(true)
      setError(undefined)
      try {
        const data = await operation(current.signal)
        if (mounted.current && !current.signal.aborted) callbacks?.onSuccess?.(data)
      } catch (error) {
        if (mounted.current && !current.signal.aborted) {
          const parsed = asError(error)
          setError(parsed)
          callbacks?.onError?.(parsed)
        }
      } finally {
        if (controller.current === current) {
          controller.current = null
          if (mounted.current) setBusy(false)
        }
      }
    },
    [],
  )
  return { busy, error, run, clearError: () => setError(undefined) }
}

export type Page = 'overview' | 'tasks' | 'accounts' | 'runs' | 'settings'
export function normalizeLegacyRoute() {
  const { hash, origin } = window.location
  if (!hash.startsWith('#/')) return
  // Keep legacy fragments on this origin, even for malformed network-path references.
  const target = new URL(origin + hash.slice(1))
  if (!target.pathname.startsWith('//'))
    window.history.replaceState(window.history.state, '', target)
}

export function readRoute(href = window.location.href) {
  const { pathname, searchParams: params } = new URL(href)
  const [, page, id] = pathname.split('/')
  const detail = page === 'tasks' ? 'task' : page === 'runs' ? 'run' : null
  if (detail && id) {
    try {
      params.set(detail, decodeURIComponent(id))
    } catch {
      // A malformed escape must not take down the whole workspace.
      params.set(detail, id)
    }
  }
  return { page: page || 'overview', params }
}

function subscribeRoute(changed: () => void) {
  const onPopState = () => {
    normalizeLegacyRoute()
    changed()
  }
  window.addEventListener('popstate', onPopState)
  window.addEventListener('workbench:navigate', changed)
  return () => {
    window.removeEventListener('popstate', onPopState)
    window.removeEventListener('workbench:navigate', changed)
  }
}

export function useRoute() {
  const href = useSyncExternalStore(subscribeRoute, () => window.location.href)
  return readRoute(href)
}

export function navigateTo(href: string, { replace = false } = {}) {
  if (href === window.location.pathname + window.location.search + window.location.hash) return
  if (replace) window.history.replaceState(null, '', href)
  else window.history.pushState(null, '', href)
  window.dispatchEvent(new Event('workbench:navigate'))
}

export function navigate(page: Page, params?: Record<string, string>) {
  const query = new URLSearchParams(params).toString()
  navigateTo(`/${page}${query ? `?${query}` : ''}`)
}
