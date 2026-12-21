import type { TaskForm } from '../../lib/taskForm'
import { toForm } from '../../lib/taskForm'
import { activityLabel, kindLabel } from '../../lib/format'
import type { ActivityKind, PacketRule, TaskDraft } from '../../types'

export const presets = {
  sign: {
    title: '群组签到',
    description: '按顺序发一条或多条消息，逐条设置间隔和每日计划。',
    action: '设置签到',
  },
  packet: {
    title: activityLabel.red_packet,
    description: '识别群红包，直接领取或跟进领取机器人的答题流程。',
    action: '设置抢红包',
  },
  giveaway: {
    title: activityLabel.giveaway,
    description: '识别抽奖消息，报名参与或确认打开活动小程序。',
    action: '设置抽奖',
  },
  reply: {
    title: '关键词回复',
    description: '收到指定关键词后自动回复，可限制每天的次数。',
    action: '设置回复',
  },
} as const

export type Preset = keyof typeof presets
export const presetNames = Object.keys(presets) as Preset[]
export function isActivityPreset(preset?: Preset) {
  return preset === 'packet' || preset === 'giveaway'
}

export const activityDefaults = {
  red_packet: { keyword: '红包', button: '领取红包', exclude: '已领完\n已抢完\n已结束' },
  giveaway: { keyword: '抽奖', button: '参与抽奖', exclude: '已开奖\n已结束' },
} as const

export function presetForm(preset: Preset, accountId: string, timezone: string): TaskForm {
  const form = toForm(undefined, accountId, timezone)
  form.enabled = false
  form.name = presets[preset].title
  if (preset === 'sign') {
    form.scheduled = true
    form.steps[0].value = '签到'
  } else if (isActivityPreset(preset)) {
    const activity = preset === 'giveaway' ? 'giveaway' : 'red_packet'
    const defaults = activityDefaults[activity]
    form.kind = 'monitor'
    form.button_mode = 'contains'
    form.include = defaults.keyword
    form.exclude = defaults.exclude
    form.steps[0].activity = activity
    return { ...form, ...packetButton(form, defaults.button) }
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
  const step = task.steps.at(-1)
  return (
    task.kind === 'monitor' &&
    step?.type === 'click' &&
    task.steps.slice(0, -1).every((step) => step.type === 'wait') &&
    task.match.buttons.length === 1 &&
    task.match.buttons[0] === step.text
  )
}

export function activityOf(task: TaskDraft): ActivityKind | undefined {
  const entry = task.steps.at(-1)
  if (entry?.type !== 'click' || !hasLinkedButton(task)) return
  if (entry.activity) return entry.activity
  for (const text of [entry.text, task.name, ...task.match.include]) {
    const redPacket = text.includes('红包')
    const giveaway = text.includes('抽奖')
    if (giveaway !== redPacket) return giveaway ? 'giveaway' : 'red_packet'
  }
}

export function isPacketTask(task: TaskDraft) {
  return (
    !!activityOf(task) ||
    task.match.button_mode === 'contains' ||
    (task.kind === 'monitor' && !!packetOf(task))
  )
}

export function taskKindLabel(task: TaskDraft) {
  const activity = activityOf(task)
  return activity ? activityLabel[activity] : isPacketTask(task) ? '群组活动' : kindLabel[task.kind]
}

export function packetFlowName(mode: PacketRule['mode'] | 'direct', activity?: ActivityKind) {
  if (mode === 'direct') return activity === 'giveaway' ? '直接参与' : '直接领取'
  if (mode === 'mini_app') return activity === 'red_packet' ? '小程序领取' : '小程序抽奖'
  return mode === 'quiz' ? '机器人答题' : '自动识别'
}

export function packetOf(task: TaskDraft) {
  const final = task.steps.at(-1)
  return final?.type === 'click' ? final.packet : undefined
}

export function delayLabel(min = 0, max?: number, activity?: ActivityKind) {
  const range = max != null && max !== min ? `${min}–${max}` : String(min)
  return `命中后延迟 ${range} 秒${activity === 'giveaway' ? '参与' : '领取'}`
}
