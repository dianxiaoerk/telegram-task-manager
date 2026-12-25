/// <reference types="vite/client" />
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { SignSequence, supportsSignSequence } from '../src/features/tasks/SignSequence'
import { toDraft, toForm, validateForm, type StepInput, type TaskForm } from '../src/lib/taskForm'

const send = (id: string, value = id) => ({ id, type: 'send' as const, value })
const wait = (id: string, value: string, maxValue?: string) => ({
  id,
  type: 'wait' as const,
  value,
  maxValue,
})

function mount(
  steps: StepInput[],
  errors: Record<string, string> = {},
  scheduled = true,
  time = '09:00',
) {
  let form = { ...toForm(), scheduled, time, steps }
  function change(fields: Partial<TaskForm>) {
    form = { ...form, ...fields }
    view.rerender(editor())
  }
  function editor() {
    return (
      <SignSequence
        form={form}
        errors={errors}
        update={(key, value) => change({ [key]: value })}
        change={change}
      />
    )
  }
  const view = render(editor())
  return () => form.steps
}

const button = (name: string) => screen.getByRole('button', { name })
const fill = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } })

describe('群组签到消息', () => {
  const a = send('a', '签到')
  const b = send('b', '/checkin')
  const c = send('c', '/sign')
  const lead = wait('lead', '0', '2.50')
  const gap = wait('gap', '0.25', '3')

  it('只接受每条消息前最多一个等待的序列，其他配置交给高级编辑', () => {
    expect(supportsSignSequence([a])).toBe(true)
    expect(supportsSignSequence([lead, a, b, gap, c])).toBe(true)
    expect(supportsSignSequence([])).toBe(false)
    expect(supportsSignSequence([lead])).toBe(false)
    expect(supportsSignSequence([a, gap])).toBe(false)
    expect(supportsSignSequence([lead, gap, a])).toBe(false)
    expect(supportsSignSequence([a, lead, gap, b])).toBe(false)
    expect(supportsSignSequence([a, { ...b, type: 'click' }, c])).toBe(false)
    expect(supportsSignSequence(Array(21).fill(a))).toBe(false)
  })

  it('单条快捷填入只改消息，输入框内换行保留在同一条消息', () => {
    const steps = mount([lead, a])
    expect(screen.getByLabelText('签到指令 *')).toHaveValue('签到')
    for (const value of ['/checkin', '/sign', '签到']) {
      fireEvent.click(button(value))
      expect(steps()).toEqual([lead, send('a', value)])
    }
    fill('签到指令 *', '早上好\n第二行')
    expect(steps()).toEqual([lead, send('a', '早上好\n第二行')])
  })

  it('新消息默认间隔 5 秒，首条前延迟可单独开关，支持小数与随机上限', async () => {
    const user = userEvent.setup()
    const steps = mount([a])
    await user.click(button('添加消息'))
    expect(steps()).toMatchObject([a, { type: 'wait', value: '5' }, { type: 'send', value: '' }])
    fill('第 2 条消息 *', '第二条')
    await user.click(screen.getByLabelText('首条前延迟'))
    fill('首条前延迟（秒）', '0')
    fill('首条前延迟随机上限（秒）', '1.5')
    const minimum = screen.getByLabelText('第 2 条前间隔（秒）')
    await user.clear(minimum)
    await user.type(minimum, '0.25')
    fill('第 2 条前间隔随机上限（秒）', '3')
    expect(steps()).toMatchObject([
      { type: 'wait', value: '0', maxValue: '1.5' },
      a,
      { type: 'wait', value: '0.25', maxValue: '3' },
      { type: 'send', value: '第二条' },
    ])
    await user.click(screen.getByLabelText('首条前延迟'))
    expect(steps().map((step) => step.type)).toEqual(['send', 'wait', 'send'])
  })

  it('旧数据连续发送不补默认等待，上下移动只交换消息，删除首条保留首条前延迟', () => {
    const original = [lead, a, b, gap, c]
    const steps = mount(original)
    expect(steps()).toBe(original)
    expect(screen.getByLabelText('第 2 条前间隔（秒）')).toHaveValue(0)
    expect(screen.getByLabelText('第 3 条前间隔随机上限（秒）')).toHaveValue(3)
    fireEvent.click(button('上移第 3 条消息'))
    expect(steps()).toEqual([lead, a, c, gap, b])
    fireEvent.click(button('下移第 1 条消息'))
    expect(steps()).toEqual([lead, c, a, gap, b])
    fireEvent.click(button('删除第 1 条消息'))
    expect(steps()).toEqual([lead, a, gap, b])
    fireEvent.click(button('删除第 2 条消息'))
    expect(steps()).toEqual([lead, a])
    expect(screen.getByLabelText('签到指令 *')).toHaveValue('签到')
  })

  it('连续发送改成 0.05 秒时保留输入中的小数点，清空随机上限后可以恢复连续发送', () => {
    const steps = mount([a, b])
    const input = screen.getByLabelText<HTMLInputElement>('第 2 条前间隔（秒）')
    input.focus()
    fireEvent.change(input, { target: { value: '0.0' } })
    expect(input.value).toBe('0.0')
    fireEvent.change(input, { target: { value: input.value + '5' } })
    expect(steps()).toMatchObject([a, { type: 'wait', value: '0.05' }, b])
    expect(input).toHaveFocus()
    fill('第 2 条前间隔随机上限（秒）', '0.75')
    fill('第 2 条前间隔（秒）', '0')
    expect(steps()).toMatchObject([a, { type: 'wait', value: '0', maxValue: '0.75' }, b])
    fill('第 2 条前间隔随机上限（秒）', '')
    expect(steps()).toEqual([a, b])
  })

  it('旧数据中显式的 0 秒保持原步骤，短间隔的时长提示不会舍入为零', () => {
    const immediate = wait('immediate', '0')
    const short = wait('short', '0.0001')
    const steps = mount([a, immediate, b, short, c])
    fill('第 2 条消息 *', '打卡')
    expect(steps()).toEqual([a, immediate, send('b', '打卡'), short, c])
    expect(screen.getByText(/最长等待/)).toHaveTextContent('0.0001 秒')
    fireEvent.click(button('删除第 2 条消息'))
    expect(steps()).toEqual([a, short, c])
  })

  it('只剩一步时可连续添加最后一条，不超出 20 步', () => {
    const steps = mount(Array.from({ length: 19 }, (_, i) => send(String(i))))
    fireEvent.click(button('添加消息'))
    expect(steps()).toHaveLength(20)
    expect(steps()[19]).toMatchObject({ type: 'send', value: '' })
    expect(button('添加消息')).toBeDisabled()
  })

  it('删除中间消息时，保留下一条原有的零间隔，焦点随之移到下一条消息', () => {
    const steps = mount([lead, a, gap, b, c])
    fireEvent.click(button('删除第 2 条消息'))
    expect(steps()).toEqual([lead, a, c])
    expect(screen.getByLabelText('第 2 条消息 *')).toHaveFocus()
  })

  it('批量输入数字时按回车不提交外层任务，取消后原序列不变', () => {
    const original = [a, gap, b]
    const steps = mount(original)
    fireEvent.click(button('按行导入'))
    expect(screen.getByLabelText('每行一条消息')).toHaveFocus()
    fill('每行一条消息', '新消息')
    expect(fireEvent.keyDown(screen.getByLabelText('新增间隔（秒）'), { key: 'Enter' })).toBe(false)
    fireEvent.click(button('取消导入'))
    expect(button('按行导入')).toHaveFocus()
    expect(steps()).toBe(original)
  })

  it('不允许空白或超长的导入覆盖原消息，长度按 Unicode 字符计算', () => {
    const original = [a]
    const steps = mount(original)
    fireEvent.click(button('按行导入'))
    fireEvent.click(screen.getByLabelText('替换现有消息'))
    fill('每行一条消息', ' \n\n')
    expect(screen.getByRole('button', { name: /^替换/ })).toBeDisabled()
    fill('每行一条消息', '🕔'.repeat(4097))
    expect(button('替换为 1 条消息')).toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent('4096')
    expect(steps()).toBe(original)
    fill('每行一条消息', '🕔'.repeat(4096))
    expect(button('替换为 1 条消息')).toBeEnabled()
  })

  it('错误定位到实际步骤下标，未配置间隔的输入框不占用步骤编号', () => {
    mount([lead, a, b, gap, c], {
      'step-0': '首条延迟错误',
      'step-2': '内容错误',
      'step-3': '等待错误',
      steps: '累计等待错误',
    })
    for (const [index, label, error] of [
      [0, '首条前延迟（秒）', '首条延迟错误'],
      [2, '第 2 条消息 *', '内容错误'],
      [3, '第 3 条前间隔（秒）', '等待错误'],
    ] as const) {
      const field = screen.getByLabelText(label)
      expect(field).toHaveAttribute('id', `task-step-${index}`)
      expect(field).toHaveAccessibleDescription(error)
      expect(document.querySelectorAll(`#task-step-${index}`)).toHaveLength(1)
    }
    expect(screen.getByText('累计等待错误')).toHaveAttribute('id', 'task-steps')
  })

  it('按行追加跳过空行、保留重复消息，不改变已有多行消息和等待', () => {
    const first = send('first', '早安\n签到')
    const steps = mount([lead, first, gap, b])
    fireEvent.click(button('按行导入'))
    fill('每行一条消息', ' 签到 \r\n \r\n签到\n/checkin')
    fill('新增间隔（秒）', '0')
    fill('新增间隔随机上限（秒）', '0.5')
    fireEvent.click(button('追加 3 条消息'))
    expect(steps()).toMatchObject([
      lead,
      first,
      gap,
      b,
      { type: 'wait', value: '0', maxValue: '0.5' },
      { type: 'send', value: '签到' },
      { type: 'wait', value: '0', maxValue: '0.5' },
      { type: 'send', value: '签到' },
      { type: 'wait', value: '0', maxValue: '0.5' },
      { type: 'send', value: '/checkin' },
    ])
    expect(new Set(steps().map((step) => step.id)).size).toBe(10)
  })

  it('明确选择替换才移除原消息，保留首条前延迟，固定 0 秒不占步骤', () => {
    const original = [lead, a, gap, b]
    const steps = mount(original)
    fireEvent.click(button('按行导入'))
    fill('每行一条消息', '一\n二')
    fireEvent.click(screen.getByLabelText('替换现有消息'))
    fill('新增间隔（秒）', '0')
    expect(steps()).toBe(original)
    fireEvent.click(button('替换为 2 条消息'))
    expect(steps()).toMatchObject([
      lead,
      { type: 'send', value: '一' },
      { type: 'send', value: '二' },
    ])
  })

  it('批量设置只作用于消息之间，补全缺失间隔，也可全部改为连续发送', () => {
    const steps = mount([lead, a, gap, b, c])
    fireEvent.click(button('批量设置间隔'))
    fill('统一间隔（秒）', '0.75')
    fill('统一间隔随机上限（秒）', '1.25')
    fireEvent.click(button('应用到 2 个间隔'))
    expect(steps()).toMatchObject([
      lead,
      a,
      { type: 'wait', value: '0.75', maxValue: '1.25' },
      b,
      { type: 'wait', value: '0.75', maxValue: '1.25' },
      c,
    ])
    fireEvent.click(button('批量设置间隔'))
    fill('统一间隔（秒）', '0')
    fireEvent.click(button('应用到 2 个间隔'))
    expect(steps()).toEqual([lead, a, b, c])
  })

  it('整批校验 20 步，超限不截断，满额时禁用需要新步骤的操作', () => {
    const original = [a]
    const steps = mount(original)
    fireEvent.click(button('按行导入'))
    fill('每行一条消息', Array(19).fill('打卡').join('\n'))
    expect(button('追加 19 条消息')).toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent('20 步')
    expect(steps()).toBe(original)
    fill('新增间隔（秒）', '0')
    fireEvent.click(button('追加 19 条消息'))
    expect(steps()).toHaveLength(20)
    expect(button('添加消息')).toBeDisabled()
    expect(screen.getByLabelText('首条前延迟')).toBeDisabled()
    expect(screen.getByLabelText('第 2 条前间隔（秒）')).toBeDisabled()
    fireEvent.click(button('批量设置间隔'))
    expect(button('应用到 19 个间隔')).toBeDisabled()
    fireEvent.click(button('取消批量设置'))
    expect(steps()).toHaveLength(20)
  })

  it('首条延迟与所有随机上限计入 7200 秒，拒绝反向区间和单步超限', () => {
    const steps = mount([wait('lead', '1', '3600'), a, b, c])
    fireEvent.click(button('批量设置间隔'))
    for (const max of ['4.9', '3600.01', '1800.1']) {
      fill('统一间隔随机上限（秒）', max)
      expect(button('应用到 2 个间隔')).toBeDisabled()
    }
    expect(screen.getByRole('alert')).toHaveTextContent('7200 秒')
    fill('统一间隔随机上限（秒）', '1800')
    fireEvent.click(button('应用到 2 个间隔'))
    expect(steps()).toHaveLength(6)
    fill('第 2 条前间隔随机上限（秒）', '1800.1')
    expect(screen.getByRole('alert')).toHaveTextContent('7200 秒')
    fill('第 2 条前间隔随机上限（秒）', '1800')
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

const timed = (id: string, value: string, extra: Partial<StepInput>) => ({
  ...send(id, value),
  ...extra,
})
describe('群组签到「按间隔 / 指定时间」切换', () => {
  it('scheduled=false 禁用指定发送时间单选并显示提示', () => {
    mount([send('a', '签到'), send('b', '打卡')], {}, false)
    expect(screen.getByRole('radio', { name: '指定发送时间' })).toBeDisabled()
    expect(screen.getByText(/开启每日计划后可用/)).toBeInTheDocument()
  })

  it('按间隔 → 指定时间自动移除前邻间隔并推算 +60 分钟，支持修改时间与随机延迟', async () => {
    const user = userEvent.setup()
    const a = send('a', '签到')
    const gap = wait('gap', '5')
    const b = send('b', '/checkin')
    const steps = mount([a, gap, b], {}, true, '09:00')
    await user.click(screen.getByRole('radio', { name: '指定发送时间' }))
    expect(steps()).toEqual([
      a,
      expect.objectContaining({ type: 'send', value: '/checkin', at: '10:00' }),
    ])
    fill('第 2 条发送时间', '14:30')
    fill('随机延迟上限（秒）', '120')
    expect(steps()[1]).toMatchObject({
      type: 'send',
      value: '/checkin',
      at: '14:30',
      jitter: '120',
    })
    await user.click(screen.getByRole('radio', { name: '按间隔等待' }))
    expect(steps()).toEqual([
      a,
      expect.objectContaining({ type: 'wait', value: '5' }),
      expect.objectContaining({ type: 'send', value: '/checkin' }),
    ])
    expect(steps()[2]).not.toHaveProperty('at')
    expect(steps()[2]).not.toHaveProperty('jitter')
  })

  it('move 只交换消息内容并保持时间槽位，remove(0) 清除新首条的 at', () => {
    const a = send('a', '早')
    const b = timed('b', '午', { at: '14:30', jitter: '60' })
    const c = timed('c', '晚', { at: '20:00' })
    const steps = mount([a, b, c], {}, true, '10:20')
    fireEvent.click(button('上移第 3 条消息'))
    expect(steps()).toMatchObject([
      { value: '早' },
      { value: '晚', at: '14:30', jitter: '60' },
      { value: '午', at: '20:00' },
    ])
    fireEvent.click(button('删除第 1 条消息'))
    const result = steps()
    expect(result).toHaveLength(2)
    expect(result[0]).toMatchObject({ value: '晚' })
    expect(result[0].at).toBeUndefined()
    expect(result[0].jitter).toBeUndefined()
    expect(result[1]).toMatchObject({ value: '午', at: '20:00' })
  })

  it('批量设置间隔保留指定发送时间消息', () => {
    const a = send('a', '早')
    const b = timed('b', '午', { at: '14:30', jitter: '60' })
    const c = timed('c', '晚', { at: '20:00' })
    const d = send('d', '夜')
    const steps = mount([a, b, c, d], {}, true, '10:20')
    fireEvent.click(button('批量设置间隔'))
    fill('统一间隔（秒）', '15')
    fireEvent.click(button('应用到 1 个间隔'))
    const result = steps()
    expect(result.filter((s) => s.at !== undefined)).toEqual([
      expect.objectContaining({ value: '午', at: '14:30', jitter: '60' }),
      expect.objectContaining({ value: '晚', at: '20:00' }),
    ])
    expect(result[result.length - 2]).toMatchObject({ type: 'wait', value: '15' })
  })

  const validBase = () => ({
    ...toForm(undefined, 'acc-1'),
    name: '每日签到',
    target: '@test_bot',
    scheduled: true,
    time: '10:20',
  })

  it('取消每日计划后保留已输入的 at 并由校验提示', () => {
    const form = {
      ...validBase(),
      scheduled: false,
      steps: [send('a', '早'), timed('b', '午', { at: '14:30' })],
    }
    expect(validateForm(form)['step-1-at']).toBe('开启每日计划后才能指定发送时间')
    const ok = { ...form, scheduled: true }
    expect(validateForm(ok)).toEqual({})
    expect(toDraft(ok).steps[1]).toEqual({ type: 'send', text: '午', at: '14:30' })
  })

  it('支持对指定时间与顺序给出严格递增校验', () => {
    const base = validBase()
    const same = { ...base, steps: [send('a', '早'), timed('b', '午', { at: '10:20' })] }
    expect(validateForm(same)['step-1-at']).toContain('不能与上一时段（10:20）相同')
    const earlier = { ...base, steps: [send('a', '早'), timed('b', '午', { at: '09:00' })] }
    expect(validateForm(earlier)['step-1-at']).toContain('指定时间必须晚于上一时段（10:20）')
    const first = { ...base, steps: [timed('a', '早', { at: '11:00' }), send('b', '午')] }
    expect(validateForm(first)['step-0-at']).toBe(
      '第 1 条消息沿用任务主触发时间，不能单独指定发送时间',
    )
  })
})

describe('按行导入的单波次等待上限', () => {
  const formWith = (steps: StepInput[]) => ({
    ...toForm(undefined, 'acc-1'),
    name: '多时段签到',
    target: '@example_bot',
    scheduled: true,
    time: '10:20',
    steps,
  })

  it('各时段按含 jitter 的独立预算校验：全局等待超 7200 但单波次未超可正常导入', () => {
    // Wave 0 waits upper = 3000 + 3000 = 6000; Wave 1 = jitter 3000 + waits 3000 + 1000 = 7000.
    // Global wait sum = 10000 (> 7200), yet each wave budget <= 7200 per backend/form validation.
    const a = send('a', '早')
    const stepsInit = [
      a,
      wait('w0a', '0', '3000'),
      send('a2', '早二'),
      wait('w0b', '0', '3000'),
      send('a3', '早三'),
      timed('c', '午', { at: '14:30', jitter: '3000' }),
      wait('w1a', '0', '3000'),
      send('d', '午二'),
      wait('w1b', '0', '1000'),
      send('d2', '午三'),
    ]
    const steps = mount(stepsInit, {}, true, '10:20')

    fireEvent.click(button('按行导入'))
    fill('每行一条消息', '晚一\n晚二')
    fill('新增间隔（秒）', '0')
    expect(document.querySelector('.sign-batch [role="alert"]')).toBeNull()
    expect(button('追加 2 条消息')).toBeEnabled()
    fireEvent.click(button('追加 2 条消息'))
    const appended = steps()
    expect(appended).toHaveLength(12)
    expect(validateForm(formWith(appended))).toEqual({})
  })

  it('跨时段全局等待未超 7200 但末波含 jitter 超 7200 时同样拦截', () => {
    const a = send('a', '早')
    const b = send('b', '早二')
    const c = timed('c', '午', { at: '14:30', jitter: '3500' })
    const w1 = wait('w1', '0', '3500')
    const d = send('d', '午二')
    const steps = mount([a, wait('w0s', '0', '500'), b, c, w1, d], {}, true, '10:20')
    fireEvent.click(button('按行导入'))
    fill('每行一条消息', '晚一\n晚二')
    fill('新增间隔（秒）', '250')
    fill('新增间隔随机上限（秒）', '300')
    // Wave 1 budget = 3500 (jitter) + 3500 (w1) + 2 * 300 = 7600 > 7200.
    expect(document.querySelector('.sign-batch [role="alert"]')).toHaveTextContent(
      '单个时段内累计等待最多 7200 秒',
    )
    expect(button('追加 2 条消息')).toBeDisabled()
    expect(steps()).toHaveLength(6)
    expect(validateForm(formWith(steps()))['step-2-at']).toBeUndefined()
  })
})
