import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, request, setCsrfToken } from '../src/lib/api'
afterEach(() => {
  vi.unstubAllGlobals()
  setCsrfToken(undefined)
})
describe('同源 API 客户端', () => {
  it('同源 cookie 和 session CSRF 一起发送，字段保持 snake_case', async () => {
    const fetcher = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true }) })
    vi.stubGlobal('fetch', fetcher)
    setCsrfToken('test-csrf')
    await request('/tasks/a', { method: 'PATCH', body: { revision: 2, account_id: 'a' } })
    expect(fetcher).toHaveBeenCalledWith(
      '/api/tasks/a',
      expect.objectContaining({
        credentials: 'same-origin',
        headers: expect.objectContaining({ 'X-CSRF-Token': 'test-csrf' }),
        body: JSON.stringify({ revision: 2, account_id: 'a' }),
      }),
    )
  })
  it('保留版本冲突状态和字段错误', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue({
          ok: false,
          status: 409,
          json: async () => ({
            error: {
              code: 'revision_conflict',
              message: '请刷新版本',
              fields: { revision: '已过期' },
            },
          }),
        }),
    )
    await expect(request('/tasks/a', { method: 'PATCH' })).rejects.toMatchObject({
      status: 409,
      code: 'revision_conflict',
      fields: { revision: '已过期' },
    })
  })
  it('读不到 JSON 时给出可恢复的错误', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        status: 404,
        json: async () => {
          throw new Error('html')
        },
      }),
    )
    await expect(request('/missing')).rejects.toMatchObject({
      status: 404,
      code: 'invalid_response',
    })
  })
  it('响应 401 时通知应用重新登录', async () => {
    const handler = vi.fn()
    window.addEventListener('workbench:unauthorized', handler)
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue({
          ok: false,
          status: 401,
          json: async () => ({ error: { message: '登录过期' } }),
        }),
    )
    await expect(request('/tasks')).rejects.toBeInstanceOf(ApiError)
    expect(handler).toHaveBeenCalledOnce()
    window.removeEventListener('workbench:unauthorized', handler)
  })
  it('将外部取消传递给 fetch，不把取消当成网络失败', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockImplementation(
          (_url, options: RequestInit) =>
            new Promise((_resolve, reject) =>
              options.signal?.addEventListener('abort', () =>
                reject(new DOMException('Aborted', 'AbortError')),
              ),
            ),
        ),
    )
    const controller = new AbortController()
    const pending = request('/tasks', { signal: controller.signal })
    controller.abort()
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
  })
})
