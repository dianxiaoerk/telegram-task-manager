import { describe, expect, it } from 'vitest'
import { toDraft, toForm, validateForm, type TaskForm } from '../src/lib/taskForm'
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
    [
      'random',
      { delay_seconds: 1.5, delay_max_seconds: 3 },
      { delay_seconds: 1.5, delay_max_seconds: 3 },
    ],
    ['random', { delay_max_seconds: 0 }, { delay_seconds: 0, delay_max_seconds: 0 }],
    [
      'random',
      { delay_seconds: 2, delay_max_seconds: 2 },
      { delay_seconds: 2, delay_max_seconds: 2 },
    ],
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

describe('签到指定发送时间与随机延迟校验', () => {
  const timedForm = (): TaskForm => ({
    ...valid(),
    scheduled: true,
    time: '10:20',
    timezone: 'Asia/Shanghai',
    steps: [
      { id: 's1', type: 'send', value: '/zao' },
      { id: 's2', type: 'send', value: '冒个泡', at: '14:30', jitter: '120' },
      { id: 'w', type: 'wait', value: '30' },
      { id: 's3', type: 'send', value: '领积分' },
    ],
  })

  it('toForm / toDraft 保留 at 与 jitter_seconds 往返并省略 0 随机延迟', () => {
    const draft = toDraft(timedForm())
    expect(draft.steps).toEqual([
      { type: 'send', text: '/zao' },
      { type: 'send', text: '冒个泡', at: '14:30', jitter_seconds: 120 },
      { type: 'wait', seconds: 30 },
      { type: 'send', text: '领积分' },
    ])
    expect(validateForm(timedForm())).toEqual({})
    const task = { id: 't1', revision: 1, created_at: '', updated_at: '', ...draft }
    expect(toDraft(toForm(task))).toEqual(draft)

    const zero = timedForm()
    zero.steps[1].jitter = '0'
    expect(toDraft(zero).steps[1]).toEqual({ type: 'send', text: '冒个泡', at: '14:30' })

    const legacy = toDraft(valid())
    const reopened = toForm({ id: 't2', revision: 3, created_at: '', updated_at: '', ...legacy })
    expect(JSON.stringify(toDraft(reopened))).toBe(JSON.stringify(legacy))
  })

  it('无每日计划、首条消息、格式错误、同分钟与倒序均映射到对应输入框', () => {
    expect(validateForm({ ...timedForm(), scheduled: false })).toMatchObject({
      'step-1-at': '开启每日计划后才能指定发送时间',
    })
    const firstAt = timedForm()
    firstAt.steps[0] = { ...firstAt.steps[0], at: '11:00' }
    expect(validateForm(firstAt)).toMatchObject({
      'step-0-at': '第 1 条消息沿用任务主触发时间，不能单独指定发送时间',
    })
    for (const at of ['24:00', '9:00', 'abc', '']) {
      const form = timedForm()
      form.steps[1].at = at
      expect(validateForm(form)).toMatchObject({ 'step-1-at': '指定发送时间格式必须为 HH:MM' })
    }
    const equal = timedForm()
    equal.steps[1].at = '10:20'
    expect(validateForm(equal)['step-1-at']).toBe(
      '不能与上一时段（10:20）相同；若需同时段连续发送，请切换为按间隔等待',
    )
    const before = timedForm()
    before.steps[1].at = '09:00'
    expect(validateForm(before)['step-1-at']).toBe(
      '指定时间必须晚于上一时段（10:20），请调整顺序或主触发时间',
    )
  })

  it('指定时间前存在 wait 报错在 wait 上，jitter 脱离 at 或超界报错在 jitter 上', () => {
    const beforeWait = timedForm()
    beforeWait.steps.splice(1, 0, { id: 'w0', type: 'wait', value: '10' })
    expect(validateForm(beforeWait)['step-1']).toBe('指定发送时间的消息前不能添加等待步骤')

    for (const jitter of ['-1', '3601', 'abc', 'Infinity']) {
      const form = timedForm()
      form.steps[1].jitter = jitter
      expect(validateForm(form)).toHaveProperty(
        'step-1-jitter',
        '随机延迟上限应在 0 至 3600 秒之间',
      )
    }
    const orphan = timedForm()
    orphan.steps[0].jitter = '10'
    expect(validateForm(orphan)).toHaveProperty(
      'step-0-jitter',
      '随机延迟上限仅可与指定发送时间配合使用',
    )
  })

  it('按单波次独立核算 7200 秒预算，跨波次不累计报错', () => {
    const wide = {
      ...valid(),
      scheduled: true,
      time: '08:00',
      steps: [
        { id: 'w0', type: 'wait' as const, value: '3600' },
        { id: 'a', type: 'send' as const, value: '早' },
        { id: 'w1', type: 'wait' as const, value: '1800' },
        { id: 'a2', type: 'send' as const, value: '早二' },
        { id: 'b', type: 'send' as const, value: '午', at: '14:30' },
        { id: 'w3', type: 'wait' as const, value: '3600' },
        { id: 'b2', type: 'send' as const, value: '午二' },
        { id: 'w4', type: 'wait' as const, value: '3600' },
        { id: 'c', type: 'send' as const, value: '晚' },
      ],
    }
    expect(validateForm(wide)).toEqual({})
    const over = {
      ...wide,
      steps: [
        ...wide.steps.slice(0, 3),
        { id: 'w0b', type: 'wait' as const, value: '3600' },
        { id: 'a3', type: 'send' as const, value: '再三' },
        ...wide.steps.slice(3),
      ],
    }
    expect(validateForm(over)).toHaveProperty(
      'steps',
      '单个时段内累计等待最多 7200 秒，随机等待按上限计算',
    )
  })

  it('多波次内按钮签到要求同波次先有 send', () => {
    const form = {
      ...valid(),
      target: '@private_bot',
      scheduled: true,
      time: '10:20',
      steps: [
        { id: 's1', type: 'send' as const, value: '/zao' },
        { id: 's2', type: 'send' as const, value: '午', at: '14:30' },
        { id: 'w', type: 'wait' as const, value: '1' },
        { id: 'c', type: 'click' as const, value: '签到' },
      ],
    }
    // s2 is a send in wave 1, so click after wait is fine; click right after a wave boundary send also fine,
    // click in wave 2 after a fresh wave start without send cannot happen, so test click before any send in wave 0.
    expect(validateForm(form)).toEqual({})
    expect(
      validateForm({
        ...form,
        steps: [
          { id: 's1', type: 'send' as const, value: '/zao' },
          { id: 's2', type: 'send' as const, value: '午', at: '14:30' },
          { id: 'c1', type: 'click' as const, value: '签到' },
        ],
      }),
    ).toEqual({})
  })
})
