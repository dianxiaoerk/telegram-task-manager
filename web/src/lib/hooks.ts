import { useCallback, useEffect, useRef, useState } from 'react'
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
export function readRoute() {
  const raw = window.location.hash.slice(1) || '/overview'
  const [pathname, query = ''] = raw.split('?')
  return {
    page: (pathname.startsWith('/') ? pathname.slice(1) : pathname) as Page,
    params: new URLSearchParams(query),
  }
}
export function useRoute() {
  const [route, setRoute] = useState(readRoute)
  useEffect(() => {
    const changed = () => setRoute(readRoute())
    window.addEventListener('hashchange', changed)
    return () => window.removeEventListener('hashchange', changed)
  }, [])
  return route
}
export function navigate(page: Page, params?: Record<string, string>) {
  const query = new URLSearchParams(params).toString()
  window.location.hash = `/${page}${query ? `?${query}` : ''}`
}
