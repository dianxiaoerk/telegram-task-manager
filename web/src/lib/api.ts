export class ApiError extends Error {
  status: number
  code: string
  fields: Record<string, string>
  constructor(
    message: string,
    status = 0,
    code = 'network_error',
    fields: Record<string, string> = {},
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.fields = fields
  }
}
export function isRevisionConflict(error?: ApiError) {
  return error?.status === 409 && (error.code === 'conflict' || error.code === 'revision_conflict')
}
type RequestOptions = {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE'
  body?: unknown
  idempotencyKey?: string
  signal?: AbortSignal
}
let csrfToken: string | undefined
export function setCsrfToken(value?: string) {
  csrfToken = value
}
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  if (!path.startsWith('/')) throw new Error('API 路径必须为相对路径')
  const { method = 'GET', body, signal } = options
  const controller = new AbortController()
  let timedOut = false
  const abort = () => controller.abort()
  if (signal?.aborted) controller.abort()
  signal?.addEventListener('abort', abort, { once: true })
  const timeout = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, path === '/ai/test' ? 65_000 : 15_000)
  try {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    if (method !== 'GET' && csrfToken) headers['X-CSRF-Token'] = csrfToken
    if (method === 'POST' && options.idempotencyKey)
      headers['Idempotency-Key'] = options.idempotencyKey
    const response = await fetch(`/api${path}`, {
      method,
      credentials: 'same-origin',
      cache: 'no-store',
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    })
    let data: unknown
    try {
      data = await response.json()
    } catch {
      throw new ApiError(
        response.status === 404
          ? '没有找到这个接口或记录，请确认新版服务已启动。'
          : '服务没有返回有效数据，请稍后重试。',
        response.status,
        'invalid_response',
      )
    }
    if (!response.ok) {
      const error = (
        data as { error?: { message?: string; code?: string; fields?: Record<string, unknown> } }
      )?.error
      const fields = Object.fromEntries(
        Object.entries(error?.fields ?? {}).map(([key, value]) => [
          key,
          Array.isArray(value) ? value.join('；') : String(value),
        ]),
      )
      if (response.status === 401 && !path.startsWith('/auth/') && path !== '/session')
        window.dispatchEvent(new Event('workbench:unauthorized'))
      throw new ApiError(
        error?.message ||
          (response.status === 404
            ? '这条记录已不存在，请刷新列表。'
            : `请求失败（${response.status}），请稍后重试。`),
        response.status,
        error?.code,
        fields,
      )
    }
    return data as T
  } catch (error) {
    if (timedOut)
      throw new ApiError(
        method === 'GET'
          ? '连接超时，请重试。'
          : '请求超时，结果尚未确认。请先查看最新记录，避免重复操作。',
        0,
        'timeout',
      )
    if (controller.signal.aborted) throw new DOMException('请求已取消', 'AbortError')
    if (error instanceof ApiError) throw error
    throw new ApiError('暂时无法连接服务，请检查本地服务和网络后重试。')
  } finally {
    clearTimeout(timeout)
    signal?.removeEventListener('abort', abort)
  }
}
export function asError(error: unknown): ApiError {
  return error instanceof ApiError
    ? error
    : new ApiError(error instanceof Error ? error.message : '操作失败，请重试。')
}
export function endpointId(id: string) {
  return encodeURIComponent(id)
}
