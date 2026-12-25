import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it } from 'vitest'
import { StepFields } from '../src/features/tasks/TaskFields'
import { toForm, type StepInput, type TaskForm } from '../src/lib/taskForm'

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

function Harness({ initial }: { initial: TaskForm }) {
  const [form, setForm] = useState(initial)
  return (
    <StepFields
      form={form}
      errors={{}}
      update={(key, value) => setForm((prev) => ({ ...prev, [key]: value }))}
      change={(patch) => setForm((prev) => ({ ...prev, ...patch }))}
    />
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
})
