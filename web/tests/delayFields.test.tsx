import { useState } from 'react'
import { fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it } from 'vitest'
import { DelayFields } from '../src/features/tasks/TaskFields'
import { presetForm } from '../src/features/tasks/presets'
import { toDraft, validateForm } from '../src/lib/taskForm'

function Editor() {
  const [form, setForm] = useState(() => ({
    ...presetForm('packet', 'account', 'Asia/Shanghai'),
    target: '-123',
  }))
  return (
    <>
      <DelayFields
        form={form}
        index={0}
        update={(key, value) => setForm((previous) => ({ ...previous, [key]: value }))}
        errors={validateForm(form)}
      />
      <output aria-label="点击配置">{JSON.stringify(toDraft(form).steps[0])}</output>
    </>
  )
}

it('在三种模式间切换并即时预览，清空输入时保持当前模式', async () => {
  const user = userEvent.setup()
  render(<Editor />)
  const group = within(screen.getByRole('group', { name: '点击前等待' }))
  const preview = group.getByRole('status')
  const step = screen.getByLabelText('点击配置')

  expect(group.getByRole('radio', { name: '立即执行' })).toBeChecked()
  expect(group.queryAllByRole('spinbutton')).toHaveLength(0)
  expect(preview).toHaveTextContent('命中后立即执行，不额外等待。')

  await user.click(group.getByRole('radio', { name: '固定延迟' }))
  const fixed = group.getByLabelText('固定等待（秒）')
  expect(fixed).toHaveValue(2)
  expect(preview).toHaveTextContent('每次固定等待 2 秒后执行。')
  await user.clear(fixed)
  expect(group.getByRole('radio', { name: '固定延迟' })).toBeChecked()
  expect(group.getByRole('alert')).toHaveTextContent('请填写固定等待时间。')
  fireEvent.change(fixed, { target: { value: '1.5' } })

  await user.click(group.getByRole('radio', { name: '随机区间' }))
  expect(group.getByLabelText('最短等待（秒）')).toHaveValue(1.5)
  const longest = group.getByLabelText('最长等待（秒）')
  fireEvent.change(longest, { target: { value: '1.5' } })
  expect(preview).toHaveTextContent('最短和最长等待时间相同，每次等待 1.5 秒后执行。')
  fireEvent.change(longest, { target: { value: '5' } })
  expect(preview).toHaveTextContent('每次在 1.5～5 秒之间随机等待后执行。')
  expect(JSON.parse(step.textContent ?? '')).toMatchObject({ delay_seconds: 1.5, delay_max_seconds: 5 })
  await user.clear(longest)
  expect(group.getByRole('radio', { name: '随机区间' })).toBeChecked()
  expect(group.getByRole('alert')).toHaveTextContent('请填写最长等待时间。')

  await user.click(group.getByRole('radio', { name: '立即执行' }))
  expect(group.queryAllByRole('spinbutton')).toHaveLength(0)
  expect(JSON.parse(step.textContent ?? '')).toEqual({
    type: 'click',
    text: '领取红包',
    activity: 'red_packet',
    delay_seconds: 0,
  })
})
