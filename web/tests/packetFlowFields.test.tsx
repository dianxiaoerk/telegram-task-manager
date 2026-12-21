/// <reference types="vite/client" />
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { PacketFlowFields } from '../src/features/tasks/PacketFlowFields'
import { presetForm } from '../src/features/tasks/presets'
import { type TaskForm, toDraft, validateForm } from '../src/lib/taskForm'
import type { PacketRule, Settings } from '../src/types'

const defaults = { bot: '', questions: 1, timeout: 30, join_text: '领取红包' }
const option = (name: string) => screen.getByRole('radio', { name })

const service = {
  configured: true,
  host: 'quiz.example.test',
  model: 'math',
  timeout: 8,
  vision: true,
}

function mount(
  packet?: PacketRule,
  errors: Record<string, string> = {},
  aiSettings?: Settings['ai'],
  preset: 'packet' | 'giveaway' = 'packet',
) {
  let form = presetForm(preset, 'test', 'Asia/Shanghai')
  form.sender = '@sender'
  form.target = '-123'
  if (packet) form.steps[0].packet = packet
  function change(fields: Partial<TaskForm>) {
    form = { ...form, ...fields }
    view.rerender(editor())
  }
  function editor() {
    return (
      <PacketFlowFields
        form={form}
        errors={errors}
        aiSettings={aiSettings}
        update={(key, value) => change({ [key]: value })}
        change={change}
      />
    )
  }
  const view = render(editor())
  return () => form
}

describe('领取方式', () => {
  it('默认直接领取，切换后保留原步骤和发送者，切回时移除整个配置', async () => {
    const user = userEvent.setup()
    const form = mount()
    const original = form()
    expect(option('直接领取')).toBeChecked()
    expect(original.steps[0]).not.toHaveProperty('packet')
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.getByText(/回调按钮/)).toBeVisible()

    for (const [name, mode] of [
      ['机器人答题', 'quiz'],
      ['小程序领取', 'mini_app'],
      ['自动识别', 'auto'],
    ]) {
      await user.click(option(name))
      expect(form().steps).toStrictEqual([
        {
          ...original.steps[0],
          packet: { ...defaults, mode, ...(mode !== 'mini_app' ? { private_only: true } : {}) },
        },
      ])
      expect(screen.getByLabelText(/领取机器人/)).toBeRequired()
      expect(validateForm(form()).packet_bot).toBeTruthy()
      await user.type(screen.getByLabelText(/领取机器人/), '@reward_bot')
      expect(form().steps[0].packet?.bot).toBe('@reward_bot')
      expect(form().sender).toBe('@sender')
      await user.click(option('直接领取'))
      expect(form()).toStrictEqual(original)
      expect(form().steps[0]).not.toHaveProperty('packet')
    }
  })

  it('可用键盘选择答题，支持多题和清空后重填等待秒数', async () => {
    const user = userEvent.setup()
    const form = mount()
    option('直接领取').focus()
    await user.keyboard('{ArrowRight}')
    expect(option('机器人答题')).toBeChecked()
    expect(screen.getByText(/人机验证.*图片.*歧义.*手动/)).toBeVisible()
    expect(screen.queryByLabelText(/私聊领取按钮/)).toBeNull()
    await user.type(screen.getByLabelText(/领取机器人/), '123456')
    await user.selectOptions(screen.getByRole('combobox'), '3')
    const timeout = screen.getByRole('spinbutton')
    await user.clear(timeout)
    expect(timeout).toHaveValue(null)
    expect(validateForm(form()).packet_timeout).toBeTruthy()
    await user.type(timeout, '300')
    expect(form().steps[0].packet).toStrictEqual({
      ...defaults,
      mode: 'quiz',
      private_only: true,
      bot: '123456',
      questions: 3,
      timeout: 300,
    })
    expect(validateForm(form())).toEqual({})
    for (const value of ['4', '5.5', '301']) {
      fireEvent.change(timeout, { target: { value } })
      expect(timeout).toBeInvalid()
      expect(validateForm(form()).packet_timeout).toBeTruthy()
    }
  })

  it('编辑小程序时回显私聊按钮，自动识别同时说明三条路径，隐藏无效值时恢复默认', async () => {
    const user = userEvent.setup()
    const saved = { ...defaults, mode: 'mini_app' as const, bot: '123456', join_text: '去抽奖' }
    const form = mount(saved)
    expect(option('小程序领取')).toBeChecked()
    expect(screen.queryByRole('combobox')).toBeNull()
    const join = screen.getByLabelText(/私聊领取按钮/)
    expect(join).toHaveValue('去抽奖')
    expect(screen.getByText(/工作台.*待确认.*活动页面.*回执/)).toBeVisible()
    await user.clear(join)
    await user.type(join, '立即参与')
    await user.click(option('自动识别'))
    expect(form().steps[0].packet).toEqual({
      ...saved,
      mode: 'auto',
      private_only: true,
      join_text: '立即参与',
    })
    expect(screen.getByText(/直接领取.*回调按钮/)).toBeVisible()
    expect(screen.getByText(/普通算术题/)).toBeVisible()
    expect(screen.getByText(/待确认/)).toBeVisible()
    await user.selectOptions(screen.getByRole('combobox'), '2')
    await user.clear(screen.getByLabelText(/私聊领取按钮/))
    expect(validateForm(form()).packet_join_text).toBeTruthy()
    await user.click(option('机器人答题'))
    expect(form().steps[0].packet).toEqual({
      ...defaults,
      mode: 'quiz',
      private_only: true,
      bot: '123456',
      questions: 2,
    })
    expect(validateForm(form())).toEqual({})
  })

  it('切换方式只重置即将隐藏的无效值，保留已填写的有效配置', () => {
    const saved: PacketRule = {
      mode: 'auto',
      bot: '@reward_bot',
      timeout: 5,
      questions: 4,
      join_text: '🎁 立即参加',
    }
    const form = mount(saved)
    expect(screen.getByRole('combobox')).toHaveDisplayValue('请选择题数')
    fireEvent.click(option('小程序领取'))
    expect(form().steps[0].packet).toEqual({ ...saved, mode: 'mini_app', questions: 1 })
    expect(validateForm(form())).toEqual({})
    fireEvent.click(option('机器人答题'))
    fireEvent.click(option('自动识别'))
    expect(screen.getByLabelText(/私聊领取按钮/)).toHaveValue(saved.join_text)
    fireEvent.change(screen.getByLabelText(/私聊领取按钮/), { target: { value: '奖'.repeat(121) } })
    fireEvent.click(option('机器人答题'))
    expect(form().steps[0].packet).toEqual({
      ...defaults,
      mode: 'quiz',
      private_only: true,
      bot: saved.bot,
      timeout: 5,
    })
    expect(validateForm(form())).toEqual({})
  })

  it('四个字段的错误都能从编辑器摘要定位到对应控件', () => {
    const errors = {
      packet_bot: '机器人无效',
      packet_timeout: '等待时间无效',
      packet_questions: '题数无效',
      packet_join_text: '按钮文字无效',
    }
    mount({ ...defaults, mode: 'auto' }, errors)
    for (const [key, message] of Object.entries(errors)) {
      const input = document.getElementById(`task-${key}`)
      input?.focus()
      expect(input).toHaveFocus()
      expect(input).toHaveAttribute('aria-invalid', 'true')
      expect(input).toHaveAccessibleDescription(new RegExp(message))
      expect(screen.getByText(message)).toHaveAttribute('role', 'alert')
    }
  })
})

it('抽奖采用独立的参与方式和报名按钮默认值', async () => {
  const user = userEvent.setup()
  const form = mount(undefined, {}, undefined, 'giveaway')
  expect(option('直接参与')).toBeChecked()
  expect(screen.queryByRole('radio', { name: '直接领取' })).toBeNull()
  await user.click(option('自动识别'))
  expect(screen.getByLabelText(/抽奖机器人/)).toBeRequired()
  expect(screen.getByLabelText(/私聊抽奖按钮/)).toHaveValue('参与抽奖')
  expect(form().steps[0].activity).toBe('giveaway')
})

describe('任务的 AI 答题授权', () => {
  it('配置服务后仍默认本地算术，主动选择后显示发送范围，切回本地删除 ai', async () => {
    const user = userEvent.setup()
    const form = mount(undefined, {}, service)
    expect(screen.queryByRole('group', { name: '答题方式' })).toBeNull()
    await user.click(option('机器人答题'))
    expect(option('本地算术')).toBeChecked()
    expect(form().steps[0].packet).not.toHaveProperty('ai')
    const group = screen.getByRole('group', { name: '答题方式' })
    expect(group).toHaveAccessibleDescription(/题文.*选项.*quiz\.example\.test.*题图/)
    await user.click(option('AI 文字题'))
    expect(form().steps[0].packet?.ai).toBe('text')
    expect(screen.getByText(/普通文字题.*验证码.*人机验证.*图片题.*手动/)).toBeVisible()
    await user.click(option('AI 文字和图片题'))
    expect(form().steps[0].packet?.ai).toBe('vision')
    expect(screen.getByText(/普通文字题和图片题.*验证码.*人机验证.*手动/)).toBeVisible()
    await user.click(option('自动识别'))
    expect(option('AI 文字和图片题')).toBeChecked()
    await user.click(option('本地算术'))
    expect(form().steps[0].packet).toStrictEqual({ ...defaults, mode: 'auto', private_only: true })
    expect(toDraft(form()).steps[0]).not.toHaveProperty('packet.ai')
  })

  it('编辑已授权的任务可回显，更换为小程序或直接领取后不沿用授权', () => {
    const saved = { ...defaults, bot: '12345', mode: 'auto', ai: 'text' } as const
    const form = mount(saved, {}, service)
    expect(option('AI 文字题')).toBeChecked()
    fireEvent.click(option('小程序领取'))
    expect(screen.queryByRole('group', { name: '答题方式' })).toBeNull()
    expect(form().steps[0].packet).toStrictEqual({ ...defaults, bot: saved.bot, mode: 'mini_app' })
    expect(saved.ai).toBe('text')
    fireEvent.click(option('机器人答题'))
    expect(option('本地算术')).toBeChecked()
    fireEvent.click(option('AI 文字和图片题'))
    fireEvent.click(option('直接领取'))
    expect(form().steps[0]).not.toHaveProperty('packet')
    fireEvent.click(option('自动识别'))
    expect(option('本地算术')).toBeChecked()
  })

  it.each([undefined, { ...service, configured: false }])('服务未配置时不能选择 AI', (config) => {
    const form = mount({ ...defaults, mode: 'quiz' }, {}, config)
    expect(option('AI 文字题')).toBeDisabled()
    expect(option('AI 文字和图片题')).toBeDisabled()
    expect(screen.getByText(/服务器未配置/)).toBeVisible()
    expect(form().steps[0].packet).not.toHaveProperty('ai')
  })

  it('服务域名缺失时禁止授权，编辑旧版 off 配置后不提交 ai', () => {
    const form = mount({ ...defaults, mode: 'auto', ai: 'off' }, {}, { ...service, host: ' ' })
    expect(option('本地算术')).toBeChecked()
    expect(option('AI 文字题')).toBeDisabled()
    expect(option('AI 文字和图片题')).toBeDisabled()
    expect(screen.getByText(/缺少服务域名/)).toBeVisible()
    fireEvent.change(screen.getByLabelText(/领取机器人/), { target: { value: '12345' } })
    expect(form().steps[0].packet).not.toHaveProperty('ai')
    expect(toDraft(form()).steps[0]).not.toHaveProperty('packet.ai')
  })

  it('图片能力撤销时明确显示已存选择和原因，允许切回文字或本地', async () => {
    const user = userEvent.setup()
    const form = mount(
      { ...defaults, mode: 'auto', ai: 'vision' },
      { packet_ai: '请检查答题权限' },
      { ...service, vision: false },
    )
    expect(option('AI 文字和图片题')).toBeChecked()
    expect(option('AI 文字和图片题')).toBeDisabled()
    expect(screen.getByText(/未启用图片/)).toBeVisible()
    expect(screen.getByText(/原任务.*不可用/)).toBeVisible()
    const group = screen.getByRole('group', { name: '答题方式' })
    expect(group).toHaveAttribute('id', 'task-packet_ai')
    expect(group).toHaveAccessibleDescription(/请检查答题权限/)
    await user.click(option('AI 文字题'))
    expect(form().steps[0].packet?.ai).toBe('text')
    await user.click(option('本地算术'))
    expect(form().steps[0].packet).not.toHaveProperty('ai')
  })
})

it('指定私聊与群发帖人分开保存，答题完成后可配置私聊收尾按钮', async () => {
  const user = userEvent.setup()
  const form = mount(undefined, {}, undefined, 'giveaway')
  expect(screen.getByText(/指定机器人私聊.*机器人答题.*自动识别/)).toBeVisible()
  await user.click(option('机器人答题'))
  expect(screen.getByLabelText('仅在指定机器人私聊答题')).toBeChecked()
  await user.type(screen.getByLabelText('抽奖机器人 *'), '@dm_bot')
  const finish = screen.getByLabelText('答题后按钮文字 *')
  await user.clear(finish)
  await user.type(finish, '收下奖励')
  expect(toDraft(form())).toMatchObject({
    match: { sender: '@sender' },
    steps: [
      { packet: { mode: 'quiz', bot: '@dm_bot', private_only: true, join_text: '收下奖励' } },
    ],
  })
  await user.click(option('自动识别'))
  expect(screen.getByLabelText('仅在指定机器人私聊答题')).toBeChecked()
  await user.click(screen.getByLabelText('仅在指定机器人私聊答题'))
  expect(toDraft(form()).steps[0]).not.toHaveProperty('packet.private_only')
})

it('自动识别说明开关验证共用同一任务，并区分静默提交和到账回执', () => {
  mount({ ...defaults, bot: '@dm_bot', mode: 'auto', private_only: true })
  expect(screen.getByText(/开启验证.*私聊答题.*关闭验证.*直接领取.*无需改配置/)).toBeVisible()
  expect(screen.getByText(/等待窗口.*未收到.*已提交.*到账/)).toBeVisible()
})
