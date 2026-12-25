import { newIdentifier } from './identifiers'
import type { ActivityKind, PacketRule, Step, Task, TaskDraft, TaskKind } from '../types'
import { clickDelayErrors, type ClickDelayInput } from './clickDelay'
import { lines } from './format'
import { parseHHMM, parseNonNeg } from './signTiming'
export interface StepInput extends ClickDelayInput {
  id: string
  type: Step['type'] | 'random-send'
  value: string
  maxValue?: string
  at?: string
  jitter?: string
  activity?: ActivityKind
  packet?: PacketRule
}
export interface TaskForm {
  name: string
  kind: TaskKind
  account_id: string
  target: string
  enabled: boolean
  scheduled: boolean
  time: string
  timezone: string
  steps: StepInput[]
  include: string
  exclude: string
  buttons: string
  button_mode?: 'exact' | 'contains'
  sender: string
  reply_text: string
  daily_limit: string
  retract_after: string
}

// Only a public chat homepage can be converted without silently dropping a topic or a message ID.
export function normalizeTarget(value: string) {
  const text = value.trim()
  const link = /^(?:https?:\/\/)?t\.me\/([a-z][a-z0-9_]{0,31})\/?$/i.exec(text)
  return link && !/^(?:c|s|joinchat|share|addstickers|proxy|socks)$/i.test(link[1])
    ? '@' + link[1]
    : text
}
export function toForm(task?: Task, accountId = '', timezone = 'Asia/Shanghai'): TaskForm {
  return {
    name: task?.name ?? '',
    kind: task?.kind ?? 'sign',
    account_id: task?.account_id ?? accountId,
    target: task?.target ?? '',
    enabled: task?.enabled ?? true,
    scheduled: !!task?.schedule,
    time: task?.schedule?.time ?? '09:00',
    timezone: task?.schedule?.timezone ?? timezone,
    steps: task?.steps.map((step) => ({
      id: newIdentifier(),
      type: 'choices' in step ? 'random-send' : step.type,
      value:
        step.type === 'wait'
          ? String(step.seconds)
          : 'choices' in step
            ? step.choices.join('\n')
            : step.text,
      ...(step.type === 'wait' && step.max_seconds != null
        ? { maxValue: String(step.max_seconds) }
        : {}),
      ...(step.type === 'send' && step.at !== undefined ? { at: step.at } : {}),
      ...(step.type === 'send' && step.jitter_seconds != null
        ? { jitter: String(step.jitter_seconds) }
        : {}),
      ...(step.type === 'click' && step.delay_seconds != null
        ? { delay: String(step.delay_seconds) }
        : {}),
      ...(step.type === 'click' && step.delay_max_seconds != null
        ? { delayMax: String(step.delay_max_seconds) }
        : {}),
      ...(step.type === 'click' && step.packet ? { packet: step.packet } : {}),
      ...(step.type === 'click' && step.activity ? { activity: step.activity } : {}),
    })) ?? [{ id: newIdentifier(), type: 'send', value: '' }],
    include: task?.match.include.join(String.fromCharCode(10)) ?? '',
    exclude: task?.match.exclude.join(String.fromCharCode(10)) ?? '',
    button_mode: task?.match.button_mode ?? 'exact',
    buttons: task?.match.buttons.join(String.fromCharCode(10)) ?? '',
    sender: task?.match.sender ?? '',
    reply_text: task?.reply.text ?? '',
    daily_limit: String(task?.reply.daily_limit ?? 1),
    retract_after: task?.reply.retract_after == null ? '' : String(task.reply.retract_after),
  }
}
export function validateDestination(form: TaskForm): Record<string, string> {
  const errors: Record<string, string> = {}
  if (!form.name.trim()) errors.name = '请填写任务名称。'
  else if ([...form.name.trim()].length > 80) errors.name = '任务名称最多 80 个字符。'
  if (!form.account_id) errors.account_id = '请选择执行账号。'
  if (!form.target.trim()) errors.target = '请先选择一个对话，或手动填写目标。'
  else if (!validTarget(normalizeTarget(form.target)))
    errors.target = '请使用群的 @用户名、公开群主页或非零数字 ID。私有群请从最近对话选择。'
  return errors
}

interface StepScanState {
  sent: boolean
  hasWaveSend: boolean
  totalWait: number
  waveWait: number
  waveJitter: number
  lastWaveClock: string
}

function validateScheduleFields(form: TaskForm, errors: Record<string, string>) {
  if (form.kind !== 'sign' || !form.scheduled) return
  if (!/^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(form.time)) errors.time = '请填写有效的每日时间。'
  try {
    new Intl.DateTimeFormat('zh-CN', { timeZone: form.timezone }).format()
  } catch {
    errors.timezone = '请输入有效的 IANA 时区，例如 Asia/Shanghai。'
  }
  if (!form.timezone.trim()) errors.timezone = '请填写时区。'
}

function validateClickStep(
  form: TaskForm,
  step: StepInput,
  index: number,
  state: StepScanState,
  errors: Record<string, string>,
) {
  if (step.type !== 'click') return
  if (form.kind === 'monitor') {
    const delayErrors = clickDelayErrors(step)
    if (delayErrors.delay) errors[`step-${index}-delay`] = delayErrors.delay
    if (delayErrors.max) errors[`step-${index}-max`] = delayErrors.max
    if (!delayErrors.delay && !delayErrors.max) {
      const upper = Number(step.delayMax || step.delay || 0)
      state.totalWait += upper
      state.waveWait += upper
    }
  }
  if (form.kind !== 'sign') return
  if (!state.hasWaveSend || form.target.trim().startsWith('-'))
    errors[`step-${index}`] = form.target.trim().startsWith('-')
      ? '群组签到请删除点击步骤，保留发送指令。点击签到按钮仅支持机器人私聊。'
      : '按钮签到需要先发送本次指令，再查找明确关联的 Bot 回复'
}

function validateWaitStep(
  step: StepInput,
  index: number,
  state: StepScanState,
  errors: Record<string, string>,
) {
  if (step.type !== 'wait') return
  if (
    !step.value.trim() ||
    !Number.isFinite(Number(step.value)) ||
    Number(step.value) < 0 ||
    Number(step.value) > 3600
  ) {
    errors[`step-${index}`] = '单步等待必须为 0 至 3600 秒，可填写小数。'
    return
  }
  const max = Number(step.maxValue?.trim() || step.value)
  if (!Number.isFinite(max) || max < Number(step.value) || max > 3600)
    errors[`step-${index}`] = '随机上限不能小于等待时间，且最多为 3600 秒。'
  else {
    state.totalWait += max
    state.waveWait += max
  }
}

function validateWaveStart(
  form: TaskForm,
  step: StepInput,
  index: number,
  state: StepScanState,
  errors: Record<string, string>,
) {
  const key = `step-${index}-at`
  if (state.waveJitter + state.waveWait > 7200)
    errors.steps = '单个时段内累计等待最多 7200 秒，随机等待按上限计算'
  state.waveWait = 0
  state.waveJitter = parseNonNeg(step.jitter) ?? 0
  state.hasWaveSend = false
  if (!form.scheduled) errors[key] = '开启每日计划后才能指定发送时间'
  else if (!state.sent) errors[key] = '第 1 条消息沿用任务主触发时间，不能单独指定发送时间'
  if (index > 0 && form.steps[index - 1].type === 'wait')
    errors[`step-${index - 1}`] = '指定发送时间的消息前不能添加等待步骤'
  const at = step.at ?? ''
  if (parseHHMM(at) === null) {
    errors[key] = '指定发送时间格式必须为 HH:MM'
    return
  }
  if (!form.scheduled) return
  if (at === state.lastWaveClock)
    errors[key] =
      `不能与上一时段（${state.lastWaveClock}）相同；若需同时段连续发送，请切换为按间隔等待`
  else if (at < state.lastWaveClock)
    errors[key] = `指定时间必须晚于上一时段（${state.lastWaveClock}），请调整顺序或主触发时间`
  state.lastWaveClock = at
}

function validateStepTiming(
  form: TaskForm,
  step: StepInput,
  index: number,
  state: StepScanState,
  errors: Record<string, string>,
) {
  if (form.kind !== 'sign') return
  if (step.at !== undefined) validateWaveStart(form, step, index, state, errors)
  if (step.jitter !== undefined && step.jitter.trim() !== '') {
    const jitter = parseNonNeg(step.jitter)
    if (jitter === null || jitter > 3600)
      errors[`step-${index}-jitter`] = '随机延迟上限应在 0 至 3600 秒之间'
    else if (step.at === undefined)
      errors[`step-${index}-jitter`] = '随机延迟上限仅可与指定发送时间配合使用'
  }
}

function validateStepContent(
  form: TaskForm,
  step: StepInput,
  index: number,
  errors: Record<string, string>,
) {
  if (step.type === 'random-send') {
    const choices = lines(step.value)
    if (form.kind !== 'sign') errors[`step-${index}`] = '随机发言仅用于签到任务。'
    else if (
      choices.length < 2 ||
      choices.length > 20 ||
      choices.some((choice) => [...choice].length > 4096)
    )
      errors[`step-${index}`] = '每行填写一条备选消息，需有 2 至 20 条，每条最多 4096 个字符。'
    return
  }
  if (step.type === 'wait') return
  if (!step.value.trim())
    errors[`step-${index}`] =
      step.type === 'send' ? '请填写发送内容。' : '请填写需要精确匹配的按钮文字。'
  else if ([...step.value].length > (step.type === 'send' ? 4096 : 120))
    errors[`step-${index}`] =
      step.type === 'send' ? '发送内容最多 4096 个字符。' : '按钮文字最多 120 个字符。'
}

function validateSteps(form: TaskForm, errors: Record<string, string>) {
  if (form.kind === 'reply') return
  if (!form.steps.length || form.steps.length > 20) errors.steps = '请添加 1 至 20 个执行步骤。'
  else if (!form.steps.some((step) => step.type !== 'wait'))
    errors.steps = '至少需要一个发送或点击动作。'
  const state: StepScanState = {
    sent: false,
    hasWaveSend: false,
    totalWait: 0,
    waveWait: 0,
    waveJitter: 0,
    lastWaveClock: form.time,
  }
  form.steps.forEach((step, index) => {
    validateClickStep(form, step, index, state, errors)
    validateWaitStep(step, index, state, errors)
    validateStepTiming(form, step, index, state, errors)
    validateStepContent(form, step, index, errors)
    if (step.type === 'send' || step.type === 'random-send') {
      state.sent = true
      state.hasWaveSend = true
    }
  })
  if (form.kind === 'sign') {
    if (state.waveJitter + state.waveWait > 7200)
      errors.steps = '单个时段内累计等待最多 7200 秒，随机等待按上限计算'
  } else if (state.totalWait > 7200) {
    errors.steps = '累计等待最多 7200 秒，随机等待按上限计算。'
  }
}

function validateMatchAndPacket(form: TaskForm, errors: Record<string, string>) {
  if (form.kind !== 'sign')
    for (const key of ['include', 'exclude', 'buttons'] as const) {
      const values = lines(form[key])
      if (values.length > 40 || values.some((value) => [...value].length > 120))
        errors[key] = '最多 40 项，每项最多 120 个字符。'
    }
  if (form.kind !== 'sign' && form.sender.trim() && !validTarget(form.sender))
    errors.sender = '指定发送者请用非零数字 ID 或 @用户名。'
  const last = form.steps.at(-1)
  const packet = last?.packet
  if (
    form.kind === 'monitor' &&
    (form.button_mode === 'contains' || packet) &&
    (last?.type !== 'click' ||
      form.steps.slice(0, -1).some((s) => s.type !== 'wait') ||
      lines(form.buttons).length !== 1 ||
      lines(form.buttons)[0] !== last.value)
  )
    errors.buttons = '请使用一个与点击步骤相同的按钮关键词，前面仅允许等待步骤。'
  if (form.kind !== 'monitor' || !packet) return
  if (!validTarget(packet.bot) || packet.bot.trim().startsWith('-'))
    errors.packet_bot = '请填写领取机器人的 @用户名或正整数 ID。'
  if (!Number.isInteger(packet.timeout) || packet.timeout < 5 || packet.timeout > 300)
    errors.packet_timeout = '等待机器人回复的时间为 5 至 300 秒。'
  if (!Number.isInteger(packet.questions) || packet.questions < 1 || packet.questions > 3)
    errors.packet_questions = '每次处理 1 至 3 道题。'
  if (!packet.join_text.trim() || [...packet.join_text.trim()].length > 120)
    errors.packet_join_text = '请填写私聊入口或答题后按钮的完整文字，最多 120 个字符。'
}

function validateReply(form: TaskForm, errors: Record<string, string>) {
  if (form.kind !== 'reply') return
  if (!form.reply_text.trim()) errors.reply_text = '请填写回复内容。'
  else if ([...form.reply_text].length > 4096) errors.reply_text = '回复内容最多 4096 个字符。'
  if (
    !form.daily_limit.trim() ||
    !Number.isSafeInteger(Number(form.daily_limit)) ||
    Number(form.daily_limit) < 1 ||
    Number(form.daily_limit) > 1000
  )
    errors.daily_limit = '每日上限必须为 1 至 1000 的整数。'
  if (
    form.retract_after.trim() &&
    (!Number.isFinite(Number(form.retract_after)) ||
      Number(form.retract_after) < 0 ||
      Number(form.retract_after) > 86400)
  )
    errors.retract_after = '撤回延迟为 0 至 86400 秒，可填写小数；留空不撤回。'
}

export function validateForm(form: TaskForm): Record<string, string> {
  const errors = validateDestination(form)
  validateScheduleFields(form, errors)
  validateSteps(form, errors)
  validateMatchAndPacket(form, errors)
  validateReply(form, errors)
  return errors
}
function validTarget(value: string) {
  const text = value.trim()
  if (/^@[A-Za-z][A-Za-z0-9_]{0,31}$/.test(text)) return true
  if (!/^-?[0-9]+$/.test(text)) return false
  try {
    const id = BigInt(text)
    return id !== 0n && id >= -(2n ** 63n) && id <= 2n ** 63n - 1n
  } catch {
    return false
  }
}
function toStep(step: StepInput, kind: TaskKind): Step {
  if (step.type === 'random-send') {
    const out: Extract<Step, { type: 'send'; choices: string[] }> = {
      type: 'send',
      choices: lines(step.value),
    }
    applyTiming(step, kind, out)
    return out
  }
  if (step.type === 'send') {
    const out: Extract<Step, { type: 'send'; text: string }> = { type: 'send', text: step.value }
    applyTiming(step, kind, out)
    return out
  }
  if (step.type === 'wait') {
    const wait: Step = { type: 'wait', seconds: Number(step.value) }
    if (step.maxValue?.trim()) wait.max_seconds = Number(step.maxValue)
    return wait
  }
  const click: Extract<Step, { type: 'click' }> = { type: 'click', text: step.value }
  if (kind === 'monitor') {
    if (step.delay || step.delayMax) click.delay_seconds = Number(step.delay || 0)
    if (step.delayMax) click.delay_max_seconds = Number(step.delayMax)
    if (step.activity) click.activity = step.activity
    if (step.packet)
      click.packet = {
        ...step.packet,
        bot: step.packet.bot.trim(),
        join_text: step.packet.join_text.trim(),
      }
  }
  return click
}
function applyTiming(
  step: StepInput,
  kind: TaskKind,
  out: { at?: string; jitter_seconds?: number },
) {
  if (kind !== 'sign') return
  if (step.at !== undefined) out.at = step.at
  const jitter = step.jitter?.trim()
  if (step.at !== undefined && jitter && Number(jitter) !== 0) out.jitter_seconds = Number(jitter)
}
export function toDraft(form: TaskForm): TaskDraft {
  return {
    name: form.name.trim(),
    kind: form.kind,
    account_id: form.account_id,
    target: normalizeTarget(form.target),
    enabled: form.enabled,
    schedule:
      form.kind === 'sign' && form.scheduled
        ? { time: form.time, timezone: form.timezone.trim() }
        : null,
    steps: form.kind === 'reply' ? [] : form.steps.map((step) => toStep(step, form.kind)),
    match:
      form.kind === 'sign'
        ? { include: [], exclude: [], buttons: [], sender: null }
        : {
            include: lines(form.include),
            exclude: lines(form.exclude),
            buttons: lines(form.buttons),
            ...(form.kind === 'monitor' && form.button_mode === 'contains'
              ? { button_mode: form.button_mode }
              : {}),
            sender: form.sender.trim() || null,
          },
    reply: {
      text: form.kind === 'reply' ? form.reply_text : '',
      daily_limit: form.kind === 'reply' ? Number(form.daily_limit) : 1,
      retract_after:
        form.kind === 'reply' && form.retract_after.trim() ? Number(form.retract_after) : null,
    },
  }
}
