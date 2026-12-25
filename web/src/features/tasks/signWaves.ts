import { newIdentifier } from '../../lib/identifiers'
import type { StepInput, TaskForm } from '../../lib/taskForm'
import { parseNonNeg, suggestedAtForStep } from '../../lib/signTiming'

export const STEP_LIMIT = 20
export const WAVE_WAIT_LIMIT = 7200
export const DEFAULT_INTERVAL = '5'

type Delay = Pick<StepInput, 'value' | 'maxValue'>

export function supportsSignSequence(steps: StepInput[]): boolean {
  return (
    steps.length > 0 &&
    steps.length <= STEP_LIMIT &&
    steps.every(
      (step, index) =>
        step.type === 'send' ||
        (step.type === 'wait' &&
          steps[index + 1]?.type === 'send' &&
          steps[index + 1]?.at === undefined),
    )
  )
}

function stepWaitUpper(step: StepInput): number {
  if (step.type !== 'wait') return 0
  const min = parseNonNeg(step.value) ?? 0
  const max = step.maxValue?.trim() ? parseNonNeg(step.maxValue) : null
  return max !== null ? Math.max(min, max) : min
}

function stepJitterUpper(step: StepInput): number {
  if (step.at === undefined) return 0
  return parseNonNeg(step.jitter) ?? 0
}

// Worst-case relative delay of each wave (index 0 = main schedule wave).
export function waveWorstWaits(steps: StepInput[]): number[] {
  const waves: number[] = [0]
  for (const step of steps) {
    if (step.type === 'send' && step.at !== undefined) {
      waves.push(stepJitterUpper(step))
    } else {
      waves[waves.length - 1] += stepWaitUpper(step)
    }
  }
  return waves
}

export function worstWaveWait(steps: StepInput[]): number {
  return Math.max(0, ...waveWorstWaits(steps))
}

export function withoutStepTiming(step: StepInput): StepInput {
  const next = { ...step }
  delete next.at
  delete next.jitter
  return next
}

const withoutTiming = withoutStepTiming

export function clearFirstStepTiming(steps: StepInput[]): StepInput[] {
  return steps.map((step, index) =>
    index === 0 && (step.at !== undefined || step.jitter !== undefined)
      ? withoutTiming(step)
      : step,
  )
}

export function removeStepAt(steps: StepInput[], index: number): StepInput[] {
  return clearFirstStepTiming(steps.filter((_, at) => at !== index))
}

export function scheduleChangePatch(form: TaskForm, scheduled: boolean): Partial<TaskForm> {
  return scheduled
    ? { scheduled: true }
    : {
        scheduled: false,
        steps: form.steps.map((step) =>
          step.at !== undefined || step.jitter !== undefined ? withoutTiming(step) : step,
        ),
      }
}

export function newWait(delay: Delay): StepInput {
  return {
    id: newIdentifier(),
    type: 'wait',
    value: delay.value,
    ...(delay.maxValue !== undefined ? { maxValue: delay.maxValue } : {}),
  }
}

export function switchMessageMode(
  steps: StepInput[],
  position: number,
  mode: 'interval' | 'at',
  formTime: string,
): StepInput[] {
  if (position <= 0) return steps
  let seen = -1
  let index = -1
  for (let i = 0; i < steps.length; i++) {
    if (steps[i].type !== 'send') continue
    seen += 1
    if (seen === position) {
      index = i
      break
    }
  }
  if (index < 0) return steps
  const msg = steps[index]
  const prevWait = index > 0 && steps[index - 1].type === 'wait' ? index - 1 : index
  if (mode === 'at') {
    if (msg.at !== undefined) return steps
    const at = suggestedAtForStep({ time: formTime, steps } as TaskForm, index)
    const clean = withoutTiming(msg)
    const nextSend: StepInput = { ...clean, at }
    return [...steps.slice(0, prevWait), nextSend, ...steps.slice(index + 1)]
  }
  if (msg.at === undefined) return steps
  const clean = withoutTiming(msg)
  const candidate = [
    ...steps.slice(0, index),
    newWait({ value: DEFAULT_INTERVAL }),
    clean,
    ...steps.slice(index + 1),
  ]
  if (candidate.length <= STEP_LIMIT && worstWaveWait(candidate) <= WAVE_WAIT_LIMIT) {
    return candidate
  }
  return [...steps.slice(0, index), clean, ...steps.slice(index + 1)]
}

export function moveMessageSlot(
  steps: StepInput[],
  messages: Array<{ index: number }>,
  position: number,
  direction: number,
): StepInput[] {
  const from = messages[position].index
  const to = messages[position + direction]?.index
  if (from === undefined || to === undefined) return steps
  const slotA = steps[from]
  const slotB = steps[to]
  const takeTiming = (slot: StepInput, content: StepInput): StepInput => {
    const next = { ...content }
    delete next.at
    delete next.jitter
    if (slot.at !== undefined) next.at = slot.at
    if (slot.jitter !== undefined) next.jitter = slot.jitter
    return next
  }
  const next = [...steps]
  next[from] = takeTiming(slotA, slotB)
  next[to] = takeTiming(slotB, slotA)
  return next
}

export function removeMessageSlot(
  steps: StepInput[],
  messages: Array<{ index: number; wait?: StepInput }>,
  position: number,
): StepInput[] {
  const { index, wait } = messages[position]
  const start = position > 0 && wait ? index - 1 : index
  const end = position === 0 ? messages[1].index : index + 1
  const next = [...steps.slice(0, start), ...steps.slice(end)]
  if (position === 0) {
    // First remaining message inherits main trigger time.
    const firstSend = next.findIndex((s) => s.type === 'send')
    if (firstSend >= 0 && next[firstSend].at !== undefined) {
      next[firstSend] = withoutTiming(next[firstSend])
    }
  }
  return next
}
