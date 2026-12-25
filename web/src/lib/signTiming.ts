import type { Step } from '../types'
import { timezoneLabel } from './format'
import type { StepInput, TaskForm } from './taskForm'

const DAY_SEC = 86400
const HHMM_RE = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/

export function parseHHMM(value?: string | null): number | null {
  if (!value || !HHMM_RE.test(value)) return null
  const [h, m] = value.split(':').map(Number)
  return h * 3600 + m * 60
}

export function parseNonNeg(value?: string | null): number | null {
  if (value === undefined || value === null || !value.trim()) return null
  const n = Number(value)
  return Number.isFinite(n) && n >= 0 ? n : null
}

function pad(n: number) {
  return String(n).padStart(2, '0')
}

function formatPoint(sec: number, withSeconds: boolean) {
  const total = Math.round(sec)
  const tod = ((total % DAY_SEC) + DAY_SEC) % DAY_SEC
  const h = Math.floor(tod / 3600)
  const m = Math.floor((tod % 3600) / 60)
  const s = tod % 60
  return `${pad(h)}:${pad(m)}${withSeconds ? ':' + pad(s) : ''}`
}

export function formatClockRange(minSec: number, maxSec: number): string {
  const minInt = Math.round(minSec)
  const maxInt = Math.round(maxSec)
  const minDay = Math.floor(minInt / DAY_SEC)
  const maxDay = Math.floor(maxInt / DAY_SEC)
  const withSeconds = minInt % 60 !== 0 || maxInt % 60 !== 0
  const endDay = maxDay > 0 ? ` (+${maxDay}天)` : ''
  if (minInt === maxInt) return formatPoint(minInt, withSeconds) + endDay
  const left =
    formatPoint(minInt, withSeconds) + (minDay > 0 && minDay !== maxDay ? ` (+${minDay}天)` : '')
  return `${left}–${formatPoint(maxInt, withSeconds)}${endDay}`
}

function formatOffset(sec: number): string {
  const s = Math.round(sec)
  if (s < 60) return `${s} 秒`
  const m = Math.floor(s / 60)
  const rest = s % 60
  return rest ? `${m} 分 ${rest} 秒` : `${m} 分`
}

export function formatOffsetRange(minSec: number, maxSec: number): string {
  if (maxSec <= 0) return '手动'
  if (Math.round(minSec) === Math.round(maxSec)) return `手动 +${formatOffset(maxSec)}`
  return `手动 +${formatOffset(minSec)}–${formatOffset(maxSec)}`
}

export function waveTimesFromSteps(baseTime: string, steps: Array<{ type: string; at?: string }>) {
  const times = [baseTime]
  for (const step of steps) {
    if (step.at !== undefined) times.push(step.at)
  }
  return times
}

export function formatDailySchedule(times: string[]): string {
  if (!times.length) return ''
  if (times.length <= 3) return `每天 ${times.join('、')}`
  return `每天 ${times[0]} 等 ${times.length} 个时段`
}

export function scheduleTimesLabel(
  schedule: { time: string } | null | undefined,
  steps: Step[],
): string {
  if (!schedule) return ''
  const times = waveTimesFromSteps(
    schedule.time,
    steps.map((s) => ({ type: s.type, at: s.type === 'send' ? s.at : undefined })),
  )
  return formatDailySchedule(times)
}

export function waveCount(steps: Array<{ at?: string }>): number {
  return 1 + steps.filter((s) => s.at !== undefined).length
}

export interface TimelineRow {
  key: string
  type: 'wait' | 'at' | 'click' | 'bubble'
  step: StepInput
  index: number
  text?: string
  timeLabel?: string
}

export interface SignTimeline {
  rows: TimelineRow[]
  times: string[]
  warnings: string[]
  datePill: string
}

function waitLabel(step: StepInput, leading: boolean): string {
  const v = step.value || '0'
  const max = step.maxValue?.trim()
  const core = max && Number(max) > Number(v) ? `${v}–${max} 秒（随机）` : `${v} 秒`
  return leading ? `首条前延迟 ${core}` : `间隔 ${core}`
}

export function computeSignTimeline(form: TaskForm): SignTimeline {
  const rows: TimelineRow[] = []
  const warnings: string[] = []
  const fallbackBase = 9 * 3600
  const parsedBase = parseHHMM(form.time)
  const base = form.scheduled ? (parsedBase ?? fallbackBase) : 0
  let minSec = base
  let maxSec = base
  const times: string[] = form.scheduled ? [form.time || '09:00'] : []

  form.steps.forEach((step, index) => {
    if (step.type === 'wait') {
      const minWait = parseNonNeg(step.value) ?? 0
      const upperRaw = parseNonNeg(step.maxValue)
      const maxWait = Math.max(minWait, upperRaw ?? minWait)
      minSec += minWait
      maxSec += maxWait
      rows.push({ key: step.id, type: 'wait', step, index, text: waitLabel(step, index === 0) })
      return
    }
    if (step.type === 'click') {
      rows.push({ key: step.id, type: 'click', step, index })
      return
    }
    if (step.at !== undefined && form.scheduled) {
      const atSec = parseHHMM(step.at)
      const jitter = parseNonNeg(step.jitter) ?? 0
      if (atSec !== null) {
        if (maxSec > atSec) {
          const prevEnd = formatClockRange(maxSec, maxSec)
          warnings.push(
            `上一时段最长延迟可能持续到 ${prevEnd}，晚于本条指定时间 ${step.at}，届时将顺延排队执行`,
          )
        }
        times.push(step.at)
        minSec = atSec
        maxSec = atSec + jitter
        const jitterText =
          step.jitter?.trim() && jitter > 0 ? ` · 随机延迟 0–${step.jitter.trim()} 秒` : ''
        rows.push({
          key: `at-${step.id}`,
          type: 'at',
          step,
          index,
          text: `指定时间 ${step.at}${jitterText}`,
        })
      } else {
        minSec = maxSec = NaN
      }
    }
    const timeLabel =
      step.at !== undefined && form.scheduled
        ? Number.isNaN(minSec)
          ? '时间待定'
          : formatClockRange(minSec, maxSec)
        : form.scheduled
          ? formatClockRange(minSec, maxSec)
          : formatOffsetRange(minSec, maxSec)
    rows.push({ key: step.id, type: 'bubble', step, index, timeLabel })
  })

  const datePill = datePillText(form, timezoneLabel(form.timezone))
  return { rows, times, warnings, datePill }
}

export function datePillText(form: TaskForm, zoneLabel: string): string {
  if (!form.scheduled) return '手动触发 · 在详情中确认发送'
  const base = parseHHMM(form.time) !== null ? form.time : '09:00'
  const times = [
    base,
    ...form.steps
      .map((step) => step.at)
      .filter((at): at is string => at !== undefined && parseHHMM(at) !== null),
  ]
  if (times.length === 1) return `定时触发 · 每天 ${times[0]} (${zoneLabel})`
  if (times.length <= 3) return `定时触发 · ${times.join(' / ')} (${zoneLabel})`
  return `定时触发 · 每天 ${times.length} 个时段 (${zoneLabel})`
}

export function suggestedAtForStep(form: TaskForm, stepIndex: number): string {
  let prev = parseHHMM(form.time || '09:00') ?? 9 * 3600
  for (let i = 0; i < stepIndex; i++) {
    const candidate = form.steps[i].at
    if (candidate !== undefined) {
      const parsed = parseHHMM(candidate)
      if (parsed !== null) prev = parsed
    }
  }
  if (Math.floor(prev / 60) >= 23 * 60 + 59) return ''
  const nextMin = Math.min(23 * 60 + 59, Math.floor(prev / 60) + 60)
  return `${pad(Math.floor(nextMin / 60))}:${pad(nextMin % 60)}`
}
