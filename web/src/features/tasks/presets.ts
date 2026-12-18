import type { TaskForm } from '../../lib/taskForm'
import { toForm } from '../../lib/taskForm'
import type { TaskDraft } from '../../types'

export const presets = {
  sign: {
    title: '群组签到',
    description: '按顺序发一条或多条消息，逐条设置间隔和每日计划。',
    action: '设置签到',
  },
  packet: {
    title: '群组抢红包',
    description: '直接领取、机器人算术答题，或确认打开抽奖小程序。',
    action: '设置抢红包',
  },
  reply: {
    title: '关键词回复',
    description: '收到指定关键词后自动回复，可限制每天的次数。',
    action: '设置回复',
  },
} as const

export type Preset = keyof typeof presets
export const presetNames = Object.keys(presets) as Preset[]

export function presetForm(preset: Preset, accountId: string, timezone: string): TaskForm {
  const form = toForm(undefined, accountId, timezone)
  form.enabled = false
  form.name = presets[preset].title
  if (preset === 'sign') {
    form.scheduled = true
    form.steps[0].value = '签到'
  } else if (preset === 'packet') {
    form.kind = 'monitor'
    form.include = '红包'
    form.exclude = '已领完\n已抢完\n已结束'
    return { ...form, ...packetButton(form, '领取红包') }
  } else {
    form.kind = 'reply'
  }
  return form
}

// The filter and the callback must refer to exactly the same label.
export function packetButton(form: TaskForm, label: string) {
  return {
    buttons: label,
    steps: [{ ...form.steps[0], type: 'click' as const, value: label.trim() }],
  }
}

export function hasLinkedButton(task: TaskDraft) {
  const [step] = task.steps
  return (
    task.kind === 'monitor' &&
    task.steps.length === 1 &&
    step.type === 'click' &&
    task.match.buttons.length === 1 &&
    task.match.buttons[0] === step.text
  )
}

export function isPacketTask(task: TaskDraft) {
  if (task.kind === 'monitor' && packetOf(task)) return true
  return (
    hasLinkedButton(task) &&
    [task.name, ...task.match.include, ...task.match.buttons].some((value) =>
      value.includes('红包'),
    )
  )
}

export const flowNames = { quiz: '机器人答题', mini_app: '小程序抽奖', auto: '自动识别' }

export function packetOf(task: TaskDraft) {
  const final = task.steps.at(-1)
  return final?.type === 'click' ? final.packet : undefined
}
