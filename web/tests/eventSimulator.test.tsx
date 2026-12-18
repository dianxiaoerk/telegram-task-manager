import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { Workbench } from '../src/context'
import { EventSimulator } from '../src/features/tasks/EventSimulator'
import type { Task } from '../src/types'

HTMLDialogElement.prototype.showModal ??= function () {
  this.open = true
}
HTMLDialogElement.prototype.close ??= function () {
  this.open = false
}
HTMLElement.prototype.scrollIntoView ??= () => {}

afterEach(() => vi.unstubAllGlobals())

const link = 'https://t.me/mybigbanana/17438'
const sample = { text: '群红包来了', buttons: [' 详情\n两行 ', '领取红包'], sender: '777' }

function renderSimulator() {
  const task: Task = {
    id: 'task',
    name: '群红包',
    kind: 'monitor',
    account_id: 'account',
    target: '-1001234567890',
    enabled: true,
    schedule: null,
    steps: [{ type: 'click', text: '领取红包' }],
    match: { include: ['红包'], exclude: [], buttons: ['领取红包'], sender: '777' },
    reply: { text: '', daily_limit: 1, retract_after: null },
    revision: 1,
    created_at: '',
    updated_at: '',
  }
  const onEvent = vi.fn()
  render(
    <Workbench.Provider
      value={{
        session: { authenticated: true, mode: 'live', version: '' },
        accounts: [],
        accountsLoading: false,
        refreshAccounts: vi.fn(),
        refreshSettings: vi.fn(),
        notify: vi.fn(),
      }}
    >
      <EventSimulator task={task} onClose={vi.fn()} onEvent={onEvent} />
    </Workbench.Provider>,
  )
  return { onEvent, input: screen.getByLabelText('消息正文或 Telegram 消息链接') }
}

it('automatically reads a pasted message link and checks the exact original labels', async () => {
  const fetcher = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(sample))
    .mockResolvedValueOnce(
      Response.json({ matched: true, reasons: [], selected_button: '领取红包' }),
    )
  vi.stubGlobal('fetch', fetcher)
  const user = userEvent.setup()
  const { input, onEvent } = renderSimulator()
  await user.click(input)
  await user.paste(link)
  expect(screen.getByRole('button', { name: '只试算匹配' })).toBeDisabled()
  const preview = within(await screen.findByRole('region', { name: '原消息预览' }))
  expect(fetcher).toHaveBeenLastCalledWith(
    '/api/tasks/task/message-sample',
    expect.objectContaining({ method: 'POST', body: JSON.stringify({ link }) }),
  )
  expect(input).toHaveValue(link)
  expect(preview.getByText(sample.text)).toBeVisible()
  expect(preview.getAllByRole('listitem').map((item) => item.textContent)).toEqual(sample.buttons)
  expect(preview.getByText(sample.sender)).toBeVisible()
  await user.click(screen.getByRole('button', { name: '只试算匹配' }))
  expect(fetcher).toHaveBeenLastCalledWith(
    '/api/tasks/task/simulate',
    expect.objectContaining({ method: 'POST', body: JSON.stringify(sample) }),
  )
  expect(await screen.findByText('选中按钮「领取红包」')).toBeVisible()
  expect(onEvent).not.toHaveBeenCalled()
  await user.click(preview.getByRole('button', { name: '编辑样本' }))
  expect(input).toHaveValue(sample.text)
  expect(screen.getByLabelText('消息上的按钮')).toHaveValue(sample.buttons.join('\n'))
  expect(screen.getByLabelText('发送者（可选）')).toHaveValue(sample.sender)
  expect(fetcher).toHaveBeenCalledTimes(2)
})

it('keeps embedded URLs as plain text and discards an import when the input is replaced', async () => {
  const fetcher = vi
    .fn<typeof fetch>()
    .mockImplementationOnce(() => new Promise<Response>(() => {}))
    .mockResolvedValueOnce(Response.json(sample))
  vi.stubGlobal('fetch', fetcher)
  const { input } = renderSimulator()
  fireEvent.change(input, { target: { value: link } })
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1))
  fireEvent.change(input, { target: { value: `正文包含 ${link}` } })
  expect(fetcher.mock.calls[0][1]?.signal?.aborted).toBe(true)
  expect(screen.getByRole('button', { name: '只试算匹配' })).toBeEnabled()
  expect(fetcher).toHaveBeenCalledTimes(1)
  fireEvent.change(input, { target: { value: link } })
  expect(await screen.findByRole('region', { name: '原消息预览' })).toBeVisible()
  expect(fetcher).toHaveBeenCalledTimes(2)
})
