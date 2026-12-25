import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { TaskEditor } from '../src/features/tasks/TaskEditor'
import { ScheduleFields, StepFields } from '../src/features/tasks/TaskFields'
import { toDraft, toForm, validateForm, type StepInput, type TaskForm } from '../src/lib/taskForm'
import type { Account, Task, TaskDraft } from '../src/types'

const baseForm = (): TaskForm => ({
  ...toForm(undefined, 'account-1'),
  kind: 'sign',
  scheduled: true,
  time: '10:20',
  steps: [
    { id: 'a', type: 'send', value: '/zao' },
    { id: 'b', type: 'send', value: '午安' },
  ],
})

function Harness({ initial, withSchedule = false }: { initial: TaskForm; withSchedule?: boolean }) {
  const [form, setForm] = useState(initial)
  const fields = {
    form,
    errors: {},
    update: (key: keyof TaskForm, value: unknown) => setForm((prev) => ({ ...prev, [key]: value })),
    change: (patch: Partial<TaskForm>) => setForm((prev) => ({ ...prev, ...patch })),
  }
  return (
    <>
      {withSchedule && <ScheduleFields {...fields} />}
      <StepFields {...fields} />
      <output aria-label="草稿步骤">{JSON.stringify(toDraft(form).steps)}</output>
    </>
  )
}

describe('高级步骤编辑器的指定时间字段', () => {
  it('非首条且前一步不是 wait 的 send 可设置 at 与 jitter，清空即恢复间隔模式', () => {
    render(<Harness initial={baseForm()} />)
    const atInput = screen.getAllByLabelText('指定发送时间（可选）')[0] as HTMLInputElement
    expect(screen.getAllByLabelText('指定发送时间（可选）')).toHaveLength(1)
    fireEvent.change(atInput, { target: { value: '14:30' } })
    const jitter = screen.getByLabelText('随机延迟上限（秒）')
    fireEvent.change(jitter, { target: { value: '60' } })
    expect((atInput as HTMLInputElement).value).toBe('14:30')
    expect((jitter as HTMLInputElement).value).toBe('60')
    fireEvent.change(atInput, { target: { value: '' } })
    expect(screen.queryByLabelText('随机延迟上限（秒）')).toBeNull()
  })

  it('前一步为 wait 时不显示指定时间编辑区', () => {
    const form = baseForm()
    const steps: StepInput[] = [form.steps[0], { id: 'w', type: 'wait', value: '5' }, form.steps[1]]
    render(<Harness initial={{ ...form, steps }} />)
    expect(screen.queryByLabelText('指定发送时间（可选）')).toBeNull()
  })

  it('带 at 步骤上移至第 1 步或被删除首步顶替时自动清除 at/jitter，不产生幽灵报错', () => {
    const form = baseForm()
    const steps: StepInput[] = [
      form.steps[0],
      { id: 'b', type: 'send', value: '午安', at: '14:30', jitter: '60' },
      { id: 'c', type: 'send', value: '晚安' },
    ]
    render(<Harness initial={{ ...form, steps }} />)
    fireEvent.click(screen.getByRole('button', { name: '上移第 2 步' }))
    const movedDraft = JSON.parse(screen.getByLabelText('草稿步骤').textContent || '[]')
    expect(movedDraft[0]).toEqual({ type: 'send', text: '午安' })
    expect(movedDraft[1]).toMatchObject({ type: 'send', text: '/zao' })
    expect(screen.queryByText(/开启每日计划后才能指定发送时间/)).toBeNull()
  })

  it('删除原第 1 步使带 at 的步骤成为首步时同样清除其 at/jitter', () => {
    const form = baseForm()
    const steps: StepInput[] = [
      form.steps[0],
      { id: 'b', type: 'send', value: '午安', at: '14:30', jitter: '60' },
    ]
    render(<Harness initial={{ ...form, steps }} />)
    fireEvent.click(screen.getByRole('button', { name: '删除第 1 步' }))
    const afterDelete = JSON.parse(screen.getByLabelText('草稿步骤').textContent || '[]')
    expect(afterDelete).toEqual([{ type: 'send', text: '午安' }])
  })

  it('关闭每天在指定时间运行开关自动清理残留 at/jitter，草稿与校验同步归零', () => {
    const form = baseForm()
    const steps: StepInput[] = [
      form.steps[0],
      { id: 'b', type: 'send', value: '午安', at: '14:30', jitter: '60' },
    ]
    render(<Harness initial={{ ...form, steps }} withSchedule />)
    fireEvent.click(screen.getByRole('checkbox', { name: /每天在指定时间运行/ }))
    const draft = JSON.parse(screen.getByLabelText('草稿步骤').textContent || '[]')
    expect(draft).toEqual([
      { type: 'send', text: '/zao' },
      { type: 'send', text: '午安' },
    ])
    expect(screen.queryByLabelText('指定发送时间（可选）')).toBeNull()
    expect(screen.queryByRole('button', { name: '清除指定时间' })).toBeNull()
  })

  it('存量残留 at 处于不可编辑位置（前一步为 wait）时始终可见且支持一键清除', () => {
    const form = baseForm()
    const steps: StepInput[] = [
      form.steps[0],
      { id: 'w', type: 'wait', value: '5' },
      { id: 'b', type: 'send', value: '午安', at: '14:30', jitter: '60' },
    ]
    render(<Harness initial={{ ...form, steps }} />)
    expect(screen.getByLabelText('指定发送时间（可选）')).toHaveValue('14:30')
    fireEvent.click(screen.getByRole('button', { name: '清除指定时间' }))
    const draft = JSON.parse(screen.getByLabelText('草稿步骤').textContent || '[]')
    expect(draft[2]).toEqual({ type: 'send', text: '午安' })
    expect(screen.queryByRole('button', { name: '清除指定时间' })).toBeNull()
  })
})

describe('关闭每日计划后保存全流程', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('关闭定时后直接预览并保存成功，提交体不含隐藏 at 且没有校验报错卡死', async () => {
    const proto = window.HTMLDialogElement.prototype as HTMLDialogElement & {
      showModal?: () => void
      close?: () => void
    }
    if (!proto.showModal)
      proto.showModal = function (this: HTMLDialogElement) {
        this.open = true
      }
    if (!proto.close)
      proto.close = function (this: HTMLDialogElement) {
        this.open = false
      }

    const account: Account = {
      id: 'account-1',
      name: '测试账号',
      username: 'tester',
      enabled: true,
      status: 'online',
      revision: 1,
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:00:00Z',
      mode: 'demo',
    }
    const task: Task = {
      id: 'task-1',
      name: '早晚签到',
      kind: 'sign',
      account_id: account.id,
      target: '@example_bot',
      enabled: true,
      schedule: { time: '10:20', timezone: 'Asia/Shanghai' },
      steps: [
        { type: 'send', text: '早安' },
        { type: 'send', text: '午安', at: '14:30', jitter_seconds: 60 },
      ],
      match: { include: [], exclude: [], buttons: [], sender: null },
      reply: { text: '', daily_limit: 1, retract_after: null },
      revision: 1,
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:00:00Z',
    }
    const updated: Task = {
      ...task,
      schedule: null,
      steps: [
        { type: 'send', text: '早安' },
        { type: 'send', text: '午安' },
      ],
      revision: 2,
    }
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(updated), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    vi.stubGlobal('fetch', fetchMock)
    const onSaved = vi.fn<(t: Task) => void>()

    render(
      <TaskEditor
        task={task}
        tasks={[]}
        accounts={[account]}
        timezone="Asia/Shanghai"
        onClose={() => {}}
        onSaved={onSaved}
      />,
    )

    fireEvent.click(screen.getByRole('checkbox', { name: /每天在指定时间运行/ }))
    expect(screen.queryByLabelText('第 2 条发送时间')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: '预览任务摘要' }))
    const saveButton = await screen.findByRole('button', { name: '确认保存' })
    expect(screen.queryByText('开启每日计划后才能指定发送时间')).toBeNull()

    fireEvent.click(saveButton)
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(updated))
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/tasks/task-1')
    const body = JSON.parse(String(init?.body)) as Partial<TaskDraft> & { revision: number }
    expect(body.revision).toBe(1)
    expect(body.schedule).toBeNull()
    expect(body.steps).toEqual([
      { type: 'send', text: '早安' },
      { type: 'send', text: '午安' },
    ])
    expect(validateForm({ ...toForm(updated, account.id), scheduled: false })).toEqual({})
  })
})
