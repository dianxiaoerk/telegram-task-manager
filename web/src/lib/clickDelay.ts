export type ClickDelayMode = 'immediate' | 'fixed' | 'random'

export interface ClickDelayInput {
  delayMode?: ClickDelayMode
  delay?: string
  delayMax?: string
}

export function clickDelayMode(input: ClickDelayInput): ClickDelayMode {
  if (input.delayMode) return input.delayMode
  if (input.delayMax) return 'random'
  return Number(input.delay || 0) === 0 ? 'immediate' : 'fixed'
}

const maxSeconds = 300

export function changeClickDelayMode(input: ClickDelayInput, mode: ClickDelayMode): ClickDelayInput {
  if (mode === 'immediate') return { delayMode: mode, delay: '0', delayMax: undefined }

  const previous = input.delay?.trim()
  const seconds = Number(previous)
  const valid = !!previous && Number.isFinite(seconds) && seconds >= 0 && seconds <= maxSeconds

  if (mode === 'fixed')
    return { delayMode: mode, delay: valid && seconds > 0 ? previous : '2', delayMax: undefined }

  const min = valid && clickDelayMode(input) !== 'immediate' ? seconds : 1
  const max = Math.min(maxSeconds, Math.floor(min) + 4)
  return { delayMode: mode, delay: String(min), delayMax: String(max) }
}

export function clickDelayErrors(input: ClickDelayInput): { delay?: string; max?: string } {
  const mode = clickDelayMode(input)
  if (mode === 'immediate') return {}
  const min = input.delay ?? (mode === 'random' ? '0' : '')
  const seconds = Number(min)
  if (mode === 'fixed') {
    if (!min.trim()) return { delay: '请填写固定等待时间。' }
    if (seconds === 0) return { delay: '需要等待 0 秒时，请选择「立即执行」。' }
    if (!Number.isFinite(seconds) || seconds < 0 || seconds > maxSeconds)
      return { delay: '固定等待时间应大于 0 秒且最多为 300 秒，可填写小数。' }
    return {}
  }
  if (!min.trim()) return { delay: '请填写最短等待时间。' }
  if (!Number.isFinite(seconds) || seconds < 0 || seconds > maxSeconds)
    return { delay: '最短等待时间应在 0 至 300 秒之间，可填写小数。' }
  const max = input.delayMax ?? ''
  const longest = Number(max)
  if (!max.trim()) return { max: '请填写最长等待时间。' }
  if (!Number.isFinite(longest) || longest < 0 || longest > maxSeconds)
    return { max: '最长等待时间应在 0 至 300 秒之间，可填写小数。' }
  if (longest < seconds) return { max: '最长等待时间不能短于最短等待时间。' }
  return {}
}

export function clickDelayLabel(min = 0, max?: number) {
  if (max != null) return `随机等待 ${min}～${max} 秒`
  return min === 0 ? '立即执行' : `固定等待 ${min} 秒`
}

export function clickDelayPreview(input: ClickDelayInput, compact = false) {
  const errors = clickDelayErrors(input)
  if (errors.delay || errors.max) return '请填写有效的等待时间。'
  const mode = clickDelayMode(input)
  const min = Number(input.delay || 0)
  const max = mode === 'random' ? Number(input.delayMax) : undefined
  if (compact) return clickDelayLabel(min, max)
  if (mode === 'immediate') return '命中后立即执行，不额外等待。'
  if (max == null) return `每次固定等待 ${min} 秒后执行。`
  return min === max
    ? `最短和最长等待时间相同，每次等待 ${min} 秒后执行。`
    : `每次在 ${min}～${max} 秒之间随机等待后执行。`
}
