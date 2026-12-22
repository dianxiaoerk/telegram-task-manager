/// <reference types="vite/client" />
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AISettings } from '../src/features/tasks/AISettings'
import type { Settings } from '../src/types'

const ai = {
  configured: true,
  host: 'quiz.example.test',
  model: 'demo-model',
  timeout: 8,
  vision: true,
}
const settings = {
  mode: 'live',
  timezone: 'Asia/Shanghai',
  telegram_configured: true,
  storage: { engine: 'sqlite', schema_version: 1 },
  capabilities: {
    ai: true,
    qr_login: true,
    live_execution: true,
    bot_management: false,
    backup: false,
  },
  ai,
} satisfies Settings

const fetcher = vi.fn<typeof fetch>()
const button = (name: string) => screen.getByRole('button', { name })

beforeEach(() => {
  vi.stubGlobal('fetch', fetcher)
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('设置页 AI 答题', () => {
  it('只展示服务信息，点击后才使用指定类型的合成题，成功显示耗时', async () => {
    const user = userEvent.setup()
    const { container } = render(<AISettings settings={settings} sessionMode="live" />)
    expect(screen.getByRole('heading', { name: 'AI 答题' })).toBeVisible()
    for (const value of [ai.host, ai.model, '8 秒', '文字已启用', '图片已启用']) {
      expect(screen.getByText(value)).toBeVisible()
    }
    expect(screen.getByText(/默认使用本地算术.*机器人答题.*自动识别.*普通选择题/)).toBeVisible()
    expect(screen.getByText(/合成题.*额度/)).toBeVisible()
    expect(container.querySelector('input, textarea')).toBeNull()
    expect(fetcher).not.toHaveBeenCalled()
    for (const [title, kind] of [
      ['文字', 'text'],
      ['图片', 'vision'],
    ]) {
      fetcher.mockResolvedValueOnce(Response.json({ ok: true, elapsed_ms: 123 }))
      expect(button(`测试${title}`)).toHaveAccessibleDescription(/合成题.*额度/)
      await user.click(button(`测试${title}`))
      expect(fetcher).toHaveBeenLastCalledWith(
        '/api/ai/test',
        expect.objectContaining({ method: 'POST', body: JSON.stringify({ kind }) }),
      )
      expect(await screen.findByRole('status')).toHaveTextContent(`${title}测试通过，耗时 123 毫秒`)
    }
    expect(fetcher).toHaveBeenCalledTimes(2)
  })

  it('演示环境、配置缺失或失效时不允许测试', () => {
    const view = render(<AISettings settings={settings} sessionMode="demo" />)
    expect(screen.getByText(/演示环境不会调用第三方/)).toBeVisible()
    expect(screen.queryByRole('button')).toBeNull()
    for (const disabled of [
      { ...settings, mode: 'demo' as const },
      { ...settings, ai: undefined },
      { ...settings, ai: { ...ai, configured: false } },
      { ...settings, ai: { ...ai, host: '' } },
      { ...settings, capabilities: { ...settings.capabilities, ai: false } },
    ]) {
      view.rerender(<AISettings settings={disabled} sessionMode="live" />)
      expect(screen.queryByRole('button')).toBeNull()
      expect(screen.getByText('文字未启用')).toBeVisible()
      expect(screen.getByText('图片未启用')).toBeVisible()
    }
    view.rerender(<AISettings settings={settings} sessionMode="live" stale />)
    expect(screen.queryByRole('button')).toBeNull()
    expect(fetcher).not.toHaveBeenCalled()
  })

  it('只开文字时隐藏图片测试，失败使用错误提示，重试清掉上次结果', async () => {
    const user = userEvent.setup()
    fetcher
      .mockResolvedValueOnce(Response.json({ ok: false, elapsed_ms: 12 }))
      .mockResolvedValueOnce(Response.json({ error: { message: '服务不可用' } }, { status: 503 }))
      .mockResolvedValueOnce(Response.json({ ok: true, elapsed_ms: 0 }))
    render(
      <AISettings settings={{ ...settings, ai: { ...ai, vision: false } }} sessionMode="live" />,
    )
    expect(screen.getByText('图片未启用')).toBeVisible()
    expect(screen.queryByRole('button', { name: '测试图片' })).toBeNull()
    await user.click(button('测试文字'))
    expect(await screen.findByRole('alert')).toHaveTextContent('文字测试未通过')
    expect(screen.queryByRole('status')).toBeNull()
    await user.click(button('测试文字'))
    expect(await screen.findByRole('alert')).toHaveTextContent('服务不可用')
    await user.click(button('测试文字'))
    expect(await screen.findByRole('status')).toHaveTextContent('耗时 0 毫秒')
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('测试中锁定两个入口，切换服务后取消旧请求', () => {
    fetcher.mockImplementationOnce(
      (_path, options) =>
        new Promise<Response>((_resolve, reject) => {
          options?.signal?.addEventListener('abort', () =>
            reject(new DOMException('取消', 'AbortError')),
          )
        }),
    )
    const view = render(<AISettings settings={settings} sessionMode="live" />)
    fireEvent.click(button('测试图片'))
    expect(button('测试图片')).toBeDisabled()
    expect(button('测试图片')).toHaveAttribute('aria-busy', 'true')
    expect(button('测试文字')).toBeDisabled()
    fireEvent.click(button('测试文字'))
    expect(fetcher).toHaveBeenCalledTimes(1)
    const signal = fetcher.mock.calls[0][1]?.signal
    view.rerender(
      <AISettings
        settings={{ ...settings, ai: { ...ai, model: 'new-model' } }}
        sessionMode="live"
      />,
    )
    expect(signal?.aborted).toBe(true)
    expect(button('测试文字')).toBeEnabled()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('响应缺少有效耗时不显示成功，也不复用上一轮通过状态', async () => {
    const user = userEvent.setup()
    fetcher
      .mockResolvedValueOnce(Response.json({ ok: true, elapsed_ms: 15 }))
      .mockResolvedValueOnce(Response.json({ ok: true }))
    render(<AISettings settings={settings} sessionMode="live" />)
    await user.click(button('测试文字'))
    expect(await screen.findByRole('status')).toHaveTextContent('文字测试通过')
    await user.click(button('测试图片'))
    expect(await screen.findByRole('alert')).toHaveTextContent('未收到有效的测试结果')
    expect(screen.queryByRole('status')).toBeNull()
  })
})
