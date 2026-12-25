import type { ActivityKind, RunStatus, Step, TaskKind } from '../types'

export const kindLabel: Record<TaskKind, string> = {
  sign: '定时签到',
  monitor: '消息监听',
  reply: '自动回复',
}
export const activityLabel: Record<ActivityKind, string> = {
  red_packet: '群组抢红包',
  giveaway: '群组抽奖',
}
export const runLabel: Record<RunStatus, string> = {
  queued: '排队中',
  running: '执行中',
  submitted: '已提交',
  succeeded: '已成功',
  failed: '执行失败',
  cancelled: '已取消',
  unknown: '结果未知',
}
export const runTone: Record<RunStatus, string> = {
  queued: 'neutral',
  running: 'sky',
  submitted: 'blue',
  succeeded: 'green',
  failed: 'red',
  cancelled: 'neutral',
  unknown: 'amber',
}
export const triggerLabel = { manual: '手动执行', schedule: '定时计划', event: '消息触发' }
export const commonTimezones = new Map([
  ['Asia/Shanghai', '北京时间'],
  ['Asia/Hong_Kong', '香港时间'],
  ['Asia/Tokyo', '东京时间'],
  ['UTC', '协调世界时'],
  ['America/New_York', '纽约时间'],
  ['Europe/London', '伦敦时间'],
])

export function timezoneLabel(timeZone: string) {
  const label = commonTimezones.get(timeZone)
  if (label) return label
  try {
    return (
      new Intl.DateTimeFormat('zh-CN', { timeZone, timeZoneName: 'longGeneric' })
        .formatToParts()
        .find((part) => part.type === 'timeZoneName')?.value || timeZone
    )
  } catch {
    return timeZone
  }
}

export function dateTime(value?: string | null, options: Intl.DateTimeFormatOptions = {}) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '时间不可用'
  return new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    ...options,
  }).format(date)
}

export function timeOnly(value?: string | null, includeSeconds = false) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return new Intl.DateTimeFormat('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    ...(includeSeconds ? { second: '2-digit' } : {}),
    hour12: false,
  }).format(date)
}

export function durationLabel(start?: string | null, end?: string | null) {
  if (!start || !end) return ''
  const ms = Date.parse(end) - Date.parse(start)
  if (!Number.isFinite(ms) || ms < 0) return ''
  if (ms < 1000) return `${ms} ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} 秒`
  const mins = Math.floor(ms / 60_000)
  const secs = Math.round((ms % 60_000) / 1000)
  return secs ? `${mins} 分 ${secs} 秒` : `${mins} 分钟`
}

export function formatHHMMInZone(value?: string | null, timeZone = 'Asia/Shanghai') {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
      timeZone,
    }).format(date)
  } catch {
    return timeOnly(value)
  }
}

export function stepLabel(step: Step) {
  const timing =
    step.type === 'send' && step.at !== undefined
      ? `指定时间 ${step.at}${step.jitter_seconds ? ` · 随机延迟 0–${step.jitter_seconds} 秒` : ''}\n`
      : ''
  if ('choices' in step) return `${timing}随机发送其中一条\n${step.choices.join('\n')}`
  if (step.type === 'wait')
    return step.max_seconds != null && step.max_seconds > step.seconds
      ? `随机等待 ${step.seconds}–${step.max_seconds} 秒`
      : `等待 ${step.seconds} 秒`
  if (step.type === 'click' && step.packet) return `处理入口「${step.text}」`
  return `${timing}${step.type === 'send' ? '发送' : '点击按钮'}「${step.text}」`
}

export function lines(text: string) {
  return text
    .split(String.fromCharCode(10))
    .map((value) => value.trim())
    .filter(Boolean)
}

export function initial(name: string) {
  return [...name.trim()][0]?.toUpperCase() || 'T'
}
