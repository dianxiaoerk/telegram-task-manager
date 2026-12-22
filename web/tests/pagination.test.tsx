import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { Workbench } from '../src/context'
import { TasksPage } from '../src/pages/Tasks'
import type { Task } from '../src/types'
afterEach(() => {
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})
it('1000 项任务只渲染当前页，切换每页数量和搜索后仍正确分页', async () => {
  window.history.replaceState(null, '', '/tasks')
  const items = Array.from({ length: 1000 }, (_, index): Task => ({
    id: `task-${index}`,
    revision: 1,
    name: `任务 ${index}`,
    kind: 'sign',
    account_id: 'a',
    target: '@test_bot',
    enabled: true,
    schedule: null,
    steps: [{ type: 'send', text: '/sign' }],
    match: { include: [], exclude: [], buttons: [], sender: null },
    reply: { text: '', daily_limit: 1, retract_after: null },
    created_at: '2026-12-16T00:00:00Z',
    updated_at: '2026-12-16T00:00:00Z',
  }))
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ items }) }))
  render(
    <Workbench.Provider
      value={{
        session: { authenticated: true, mode: 'demo', version: 'test' },
        accounts: [],
        accountsLoading: false,
        refreshAccounts: vi.fn(),
        refreshSettings: vi.fn(),
        notify: vi.fn(),
      }}
    >
      <TasksPage />
    </Workbench.Provider>,
  )
  await waitFor(() => expect(screen.getAllByTestId('task-row')).toHaveLength(25))
  expect(screen.getByRole('button', { name: '查看任务 任务 0' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '下一页任务' }))
  expect(screen.getAllByTestId('task-row')).toHaveLength(25)
  expect(screen.getByRole('button', { name: '查看任务 任务 25' })).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('每页任务数'), { target: { value: '50' } })
  expect(screen.getAllByTestId('task-row')).toHaveLength(50)
  fireEvent.change(screen.getByLabelText('搜索任务'), { target: { value: '任务 999' } })
  expect(screen.getAllByTestId('task-row')).toHaveLength(1)
  expect(screen.getByRole('button', { name: '下一页任务' })).toBeDisabled()
})
