import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useMutation, useResource } from '../src/lib/hooks'
afterEach(() => vi.unstubAllGlobals())
describe('请求竞态', () => {
  it('页面隐藏时停止轮询，重新可见时立即读取', async () => {
    vi.useFakeTimers()
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    const fetcher = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ items: [] }) })
    vi.stubGlobal('fetch', fetcher)
    const hook = renderHook(() => useResource('/tasks'))
    try {
      await act(async () => {
        await Promise.resolve()
      })
      expect(fetcher).toHaveBeenCalledTimes(1)
      act(() => {
        visibility.mockReturnValue('hidden')
        document.dispatchEvent(new Event('visibilitychange'))
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(12000)
      })
      expect(fetcher).toHaveBeenCalledTimes(1)
      await act(async () => {
        visibility.mockReturnValue('visible')
        document.dispatchEvent(new Event('visibilitychange'))
      })
      expect(fetcher).toHaveBeenCalledTimes(2)
    } finally {
      hook.unmount()
      vi.useRealTimers()
    }
  })
  it('切换实体后忽略旧响应，旧请求会被取消', async () => {
    const resolvers: Array<(value: unknown) => void> = []
    const signals: AbortSignal[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((_url, options: RequestInit) => {
        signals.push(options.signal!)
        return new Promise((resolve) => resolvers.push(resolve))
      }),
    )
    const { result, rerender } = renderHook(
      ({ path }) => useResource<{ id: string }>(path, false),
      { initialProps: { path: '/runs/old' } },
    )
    rerender({ path: '/runs/new' })
    expect(signals[0].aborted).toBe(true)
    await act(async () => resolvers[1]({ ok: true, json: async () => ({ id: 'new' }) }))
    await waitFor(() => expect(result.current.data?.id).toBe('new'))
    await act(async () => resolvers[0]({ ok: true, json: async () => ({ id: 'old' }) }))
    expect(result.current.data?.id).toBe('new')
  })
  it('同步双击只提交一次写入', async () => {
    let complete: (value: string) => void = () => {}
    const operation = vi.fn(
      () =>
        new Promise<string>((resolve) => {
          complete = resolve
        }),
    )
    const success = vi.fn()
    const { result } = renderHook(useMutation)
    act(() => {
      void result.current.run(operation, { onSuccess: success })
      void result.current.run(operation, { onSuccess: success })
    })
    expect(operation).toHaveBeenCalledOnce()
    await act(async () => complete('done'))
    expect(success).toHaveBeenCalledWith('done')
  })
})
