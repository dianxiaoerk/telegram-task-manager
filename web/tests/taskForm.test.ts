import { describe, expect, it } from 'vitest'
import { toDraft, toForm, validateForm } from '../src/lib/taskForm'
import { clickDelayMode } from '../src/lib/clickDelay'
import { lines, runLabel, runTone } from '../src/lib/format'
import {
  activityOf,
  hasLinkedButton,
  packetButton,
  presetForm,
} from '../src/features/tasks/presets'
const valid = () => ({
  ...toForm(undefined, 'account-1'),
  name: '每日签到',
  target: '@test_bot',
  steps: [{ id: 's1', type: 'send' as const, value: '/sign' }],
})
describe('任务草稿与服务边界', () => {
  it('红包按钮的动作和触发匹配共享去空格后的完整文字，保留正文内部空格', () => {
    const form = presetForm('packet', 'account-1', 'Asia/Shanghai')
    const draft = toDraft({ ...form, ...packetButton(form, '  🎁 立即 领取  '), target: '-123' })
    expect(hasLinkedButton(draft)).toBe(true)
    expect(draft.match.buttons).toEqual(['🎁 立即 领取'])
    expect(draft.steps).toEqual([{ type: 'click', text: '🎁 立即 领取', activity: 'red_packet' }])
    expect(draft.enabled).toBe(false)
    expect(draft.schedule).toBeNull()
  })
  it('抽奖保存为独立用途，并能识别已有的抽奖任务', () => {
    const form = { ...presetForm('giveaway', 'account-1', 'Asia/Shanghai'), target: '-123' }
    const draft = toDraft(form)
    expect(draft).toMatchObject({
      name: '群组抽奖',
      enabled: false,
      match: { include: ['抽奖'], buttons: ['参与抽奖'], exclude: ['已开奖', '已结束'] },
      steps: [{ type: 'click', text: '参与抽奖', activity: 'giveaway' }],
    })
    expect(
      toDraft(toForm({ id: 'raffle', revision: 1, created_at: '', updated_at: '', ...draft })),
    ).toEqual(draft)
    expect(
      activityOf({ ...draft, name: '群组抢红包', steps: [{ type: 'click', text: '参与抽奖' }] }),
    ).toBe('giveaway')
  })
  it('群组签到预设只发送消息，禁止把私聊机器人的点击步骤加到群组', () => {
    const form = { ...presetForm('sign', 'account-1', 'Asia/Shanghai'), target: '-1002000000001' }
    expect(toDraft(form)).toMatchObject({
      enabled: false,
      steps: [{ type: 'send', text: '签到' }],
      schedule: { time: '09:00', timezone: 'Asia/Shanghai' },
    })
    expect(
      validateForm({ ...form, steps: [...form.steps, { id: 'b', type: 'click', value: '签到' }] }),
    ).toHaveProperty('step-1')
  })
  it('将表单转换为严格白名单的 snake_case 草稿', () => {
    expect(toDraft(valid())).toEqual({
      name: '每日签到',
      kind: 'sign',
      account_id: 'account-1',
      target: '@test_bot',
      enabled: true,
      schedule: null,
      steps: [{ type: 'send', text: '/sign' }],
      match: { include: [], exclude: [], buttons: [], sender: null },
      reply: { text: '', daily_limit: 1, retract_after: null },
    })
    expect(validateForm(valid())).toEqual({})
  })
  it('编辑签到时保留随机发言词库、重复选项和固定间隔', () => {
    const form = {
      ...valid(),
      steps: [
        { id: 'one', type: 'random-send' as const, value: '签到\n早上好\n签到' },
        { id: 'gap', type: 'wait' as const, value: '2' },
        { id: 'two', type: 'random-send' as const, value: '签到\n早上好' },
      ],
    }
    expect(validateForm(form)).toEqual({})
    const draft = toDraft(form)
    expect(draft.steps).toEqual([
      { type: 'send', choices: ['签到', '早上好', '签到'] },
      { type: 'wait', seconds: 2 },
      { type: 'send', choices: ['签到', '早上好'] },
    ])
    expect(
      toDraft(toForm({ id: 'random', revision: 1, created_at: '', updated_at: '', ...draft })),
    ).toEqual(draft)
    expect(validateForm({ ...form, kind: 'monitor' })).toHaveProperty('step-0')
  })
  it('有时区的每日计划只适用于 sign', () => {
    const form = { ...valid(), scheduled: true, time: '08:30', timezone: 'Asia/Shanghai' }
    expect(toDraft(form).schedule).toEqual({ time: '08:30', timezone: 'Asia/Shanghai' })
    expect(validateForm({ ...form, timezone: 'Not/AZone' })).toHaveProperty('timezone')
    expect(toDraft({ ...form, kind: 'monitor' }).schedule).toBeNull()
  })
  it('保留重复的消息按钮，以便后端检测歧义', () =>
    expect(lines('领取\n领取')).toEqual(['领取', '领取']))
  it('0 表示立即撤回，小数延迟也必须保留', () => {
    for (const value of ['0', '0.25', '86400']) {
      const form = { ...valid(), kind: 'reply' as const, reply_text: '收到', retract_after: value }
      expect(validateForm(form)).toEqual({})
      expect(toDraft(form).reply.retract_after).toBe(Number(value))
    }
  })
  it.each(['-1', '86400.1', 'Infinity', 'NaN'])('拒绝无效的撤回延迟 %s', (value) => {
    expect(
      validateForm({ ...valid(), kind: 'reply', reply_text: '收到', retract_after: value }),
    ).toHaveProperty('retract_after')
  })
  it.each(['0', '1001', '1.5'])('拒绝无效每日上限 %s', (value) => {
    expect(
      validateForm({ ...valid(), kind: 'reply', reply_text: '收到', daily_limit: value }),
    ).toHaveProperty('daily_limit')
  })
  it('发送回复时不携带额外步骤', () =>
    expect(toDraft({ ...valid(), kind: 'reply', reply_text: '你好' }).steps).toEqual([]))
  it('拒绝没有发送或点击动作的执行步骤', () =>
    expect(
      validateForm({ ...valid(), steps: [{ id: 'w', type: 'wait', value: '1' }] }),
    ).toHaveProperty('steps'))
  it('sign 的 click 必须在本次 send 之后', () => {
    const click = { id: 'c', type: 'click' as const, value: '签到' }
    expect(validateForm({ ...valid(), steps: [click] })).toHaveProperty('step-0')
    expect(validateForm({ ...valid(), steps: [...valid().steps, click] })).toEqual({})
    expect(validateForm({ ...valid(), kind: 'monitor', steps: [click] })).toEqual({})
  })
  it('步骤数量和等待总时长受约束', () => {
    expect(
      validateForm({ ...valid(), steps: Array.from({ length: 21 }, () => valid().steps[0]) }),
    ).toHaveProperty('steps')
    const wait = { id: 'w', type: 'wait' as const, value: '3600' }
    expect(
      validateForm({ ...valid(), steps: [...valid().steps, wait, wait, wait] }),
    ).toHaveProperty('steps')
    expect(
      validateForm({ ...valid(), steps: [...valid().steps, { ...wait, value: '3600.1' }] }),
    ).toHaveProperty('step-1')
  })
  it('限制任务名、发送文字、按钮和匹配规则的长度', () => {
    expect(validateForm({ ...valid(), name: '名'.repeat(81) })).toHaveProperty('name')
    expect(
      validateForm({ ...valid(), steps: [{ id: 's', type: 'send', value: '字'.repeat(4097) }] }),
    ).toHaveProperty('step-0')
    expect(validateForm({ ...valid(), kind: 'monitor', buttons: 'a'.repeat(121) })).toHaveProperty(
      'buttons',
    )
    expect(
      validateForm({
        ...valid(),
        kind: 'monitor',
        include: Array.from({ length: 41 }, (_, index) => `a${index}`).join('\n'),
      }),
    ).toHaveProperty('include')
  })
  it.each([
    'test_bot',
    'https://t.me/+invite',
    'https://t.me/test_bot/123',
    'https://t.me/c/',
    '0',
  ])('不接受无效目标 %s', (target) =>
    expect(validateForm({ ...valid(), target })).toHaveProperty('target'),
  )
  it.each(['https://t.me/test_bot', 't.me/test_bot/', '  @test_bot  '])(
    '公开对话 %s 转换为 API 接受的目标',
    (target) => {
      const input = { ...valid(), target }
      expect(validateForm(input)).toEqual({})
      expect(toDraft(input).target).toBe('@test_bot')
    },
  )
  it('已提交不标成成功，也不使用绿色成功标记', () => {
    expect(runLabel.submitted).toBe('已提交')
    expect(runTone.submitted).toBe('blue')
  })
})

describe('点击前等待兼容已保存的任务', () => {
  const form = () => ({ ...presetForm('packet', 'account-1', 'Asia/Shanghai'), target: '-123' })

  it.each([
    ['immediate', {}, {}],
    ['immediate', { delay_seconds: 0 }, { delay_seconds: 0 }],
    ['fixed', { delay_seconds: 1.5 }, { delay_seconds: 1.5 }],
    ['random', { delay_seconds: 1.5, delay_max_seconds: 3 }, { delay_seconds: 1.5, delay_max_seconds: 3 }],
    ['random', { delay_max_seconds: 0 }, { delay_seconds: 0, delay_max_seconds: 0 }],
    ['random', { delay_seconds: 2, delay_max_seconds: 2 }, { delay_seconds: 2, delay_max_seconds: 2 }],
  ])('回显 %s 并使用原 API 字段保存（%j）', (mode, saved, expected) => {
    const draft = toDraft(form())
    Object.assign(draft.steps[0], saved)
    const reopened = toForm(draft as Parameters<typeof toForm>[0])
    expect(clickDelayMode(reopened.steps[0])).toBe(mode)
    expect(validateForm(reopened)).toEqual({})
    const roundTrip = toDraft(reopened)
    expect(roundTrip.match.button_mode).toBe('contains')
    expect(roundTrip.steps[0]).toEqual({
      type: 'click',
      text: '领取红包',
      activity: 'red_packet',
      ...expected,
    })
  })

  it.each([
    ['-1', '2', 'delay', '最短等待时间应在 0 至 300 秒之间，可填写小数。'],
    ['2', '1', 'max', '最长等待时间不能短于最短等待时间。'],
    ['1', '301', 'max', '最长等待时间应在 0 至 300 秒之间，可填写小数。'],
    ['1', '', 'max', '请填写最长等待时间。'],
    ['', '1', 'delay', '请填写最短等待时间。'],
  ])('校验随机等待 %s～%s 时指出需要修改的输入', (delay, delayMax, field, message) => {
    const input = form()
    Object.assign(input.steps[0], { delayMode: 'random', delay, delayMax })
    expect(validateForm(input)).toEqual({ [`step-0-${field}`]: message })
  })
})
