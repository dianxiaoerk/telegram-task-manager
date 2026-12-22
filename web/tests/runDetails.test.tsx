import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { Workbench } from '../src/context'
import { RunDetails } from '../src/features/runs/RunDetails'

// jsdom does not implement the native dialog methods exercised in Chrome.
HTMLDialogElement.prototype.showModal ??= function () {
  this.open = true
}
HTMLDialogElement.prototype.close ??= function () {
  this.open = false
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it.each([
  ['pending', '等待撤回'],
  ['deleting', '正在撤回'],
  ['failed', '撤回未提交'],
  ['done', '已撤回'],
  ['unknown', '撤回结果未知'],
])('回复提交后独立展示撤回状态 %s 和原步骤编号', async (status, label) => {
  const created = '2026-12-17T01:00:00Z'
  const payload = {
    run: {
      id: 'run-1',
      task_name: '测试回复',
      ...(status === 'pending' ? { current_task_name: '改名后的回复任务' } : {}),
      kind: 'reply',
      trigger: 'event',
      task_revision: 1,
      account_name: '账号',
      target: '777',
      status: 'submitted',
      created_at: created,
    },
    actions: [
      {
        id: 'act-1',
        type: 'send',
        step_index: 1,
        message_id: 321,
        created_at: created,
        status: 'submitted',
      },
    ],
    retractions: [
      {
        status,
        message_id: 321,
        due_at: '2026-12-17T01:01:00Z',
        finished_at: status === 'done' ? '2026-12-17T01:01:01Z' : null,
        reason: status === 'unknown' ? '网络中断，需核对' : '',
      },
    ],
  }
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => payload }))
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
      <RunDetails runId="run-1" onClose={vi.fn()} onUpdated={vi.fn()} />
    </Workbench.Provider>,
  )
  expect(await screen.findByText('测试回复')).toBeVisible()
  if (status === 'pending') {
    expect(screen.getByText('改名后的回复任务')).toBeVisible()
    expect(screen.getByText('执行时的任务名称')).toBeVisible()
  }
  expect(screen.getByText(label)).toBeVisible()
  expect(screen.getByText('2. 发送消息')).toBeVisible()
  fireEvent.click(screen.getByText('技术详情'))
  expect(screen.getByText(/动作 ID · act-1/)).toBeVisible()
  expect(screen.getByText(/计划撤回时间/)).toBeVisible()
  if (status === 'unknown') {
    expect(screen.getByText(/网络中断，需核对/)).toBeVisible()
    expect(screen.getByText(/不会自动重试/)).toBeVisible()
  }
})
