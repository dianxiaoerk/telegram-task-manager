import { useState } from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it } from 'vitest'
import { ScheduleFields } from '../src/features/tasks/TaskFields'
import { timezoneLabel } from '../src/lib/format'
import { toDraft, toForm, type TaskForm } from '../src/lib/taskForm'

function Form({ initialZone = 'Asia/Shanghai' }: { initialZone?: string }) {
  const [form, setForm] = useState({
    ...toForm(undefined, 'account', initialZone),
    scheduled: true,
  })
  const change = (fields: Partial<TaskForm>) => setForm((previous) => ({ ...previous, ...fields }))
  return (
    <>
      <ScheduleFields
        form={form}
        update={(key, value) => change({ [key]: value })}
        change={change}
        errors={{}}
      />
      <output aria-label="保存的时区">{toDraft(form).schedule?.timezone}</output>
    </>
  )
}

it('展开全部中文选项，同时使用原时区标识保存', async () => {
  const user = userEvent.setup()
  render(<Form />)
  const select = screen.getByRole('combobox', { name: '时区' })
  expect(select).toHaveDisplayValue('北京时间')
  expect(screen.getAllByRole('option')).toHaveLength(7)
  expect(screen.getByLabelText('保存的时区')).toHaveTextContent('Asia/Shanghai')
  await user.selectOptions(select, 'Europe/London')
  expect(select).toHaveDisplayValue('伦敦时间')
  expect(screen.getByLabelText('保存的时区')).toHaveTextContent('Europe/London')
})

it('加载已有自定义时区，支持编辑后再切回常用选项', async () => {
  const user = userEvent.setup()
  render(<Form initialZone="America/Los_Angeles" />)
  const select = screen.getByRole('combobox', { name: '时区' })
  const input = screen.getByRole('textbox', { name: '时区标识' })
  expect(select).toHaveDisplayValue('其他时区')
  expect(input).toHaveValue('America/Los_Angeles')
  expect(timezoneLabel('America/Los_Angeles')).toMatch(/太平洋/)
  await user.clear(input)
  await user.type(input, 'Asia/Seoul')
  expect(screen.getByLabelText('保存的时区')).toHaveTextContent('Asia/Seoul')
  await user.selectOptions(select, 'Asia/Tokyo')
  expect(select).toHaveDisplayValue('东京时间')
  expect(input).not.toBeInTheDocument()
})
