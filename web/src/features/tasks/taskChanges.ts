import { toDraft } from '../../lib/taskForm'
import type { TaskForm } from '../../lib/taskForm'
import type { TaskDraft } from '../../types'

const hidden = {
  sign: ['match', 'reply'],
  monitor: ['schedule', 'reply'],
  reply: ['schedule', 'steps'],
} as const
const sectionLabels = {
  match: '消息匹配',
  reply: '回复设置',
  schedule: '每日计划',
  steps: '执行步骤',
}
const conflictFields: Record<string, string[]> = {
  '任务名称': ['name'],
  '任务类型': ['kind'],
  '执行账号': ['account_id'],
  '目标对话': ['target'],
  '启停状态': ['enabled'],
  '执行步骤': ['steps'],
  '正文包含': ['match.include'],
  '正文排除': ['match.exclude'],
  '按钮匹配方式': ['match.button_mode'],
  '按钮文字': ['match.buttons'],
  '指定发送者': ['match.sender'],
  '消息匹配': [
    'match.include',
    'match.exclude',
    'match.buttons',
    'match.button_mode',
    'match.sender',
  ],
  '回复内容': ['reply.text'],
  '每日回复上限': ['reply.daily_limit'],
  '自动撤回': ['reply.retract_after'],
  '回复设置': ['reply.text', 'reply.daily_limit', 'reply.retract_after'],
  '每日计划': ['schedule'],
  '执行时间': ['schedule', 'schedule.time'],
  '时区': ['schedule', 'schedule.timezone'],
}

// Always compare values built by toDraft, with stable keys and no editor-only step IDs.
function same(left: unknown, right: unknown) {
  return JSON.stringify(left) === JSON.stringify(right)
}

export function taskPatch(base: TaskForm, draft: TaskDraft): Partial<TaskDraft> {
  const original = toDraft(base)
  return Object.fromEntries(
    Object.entries(draft).filter(([key, value]) => !same(value, original[key as keyof TaskDraft])),
  )
}

export function mergeTaskForms(base: TaskForm, local: TaskForm, latest: TaskForm) {
  const original = toDraft(base)
  const mine = toDraft(local)
  const remote = toDraft(latest)
  const conflicts = new Set<string>()
  const form = { ...latest }

  // Compare the submitted values, but retain the user's editable text for local changes.
  function takeLocal(label: string, read: (draft: TaskDraft) => unknown) {
    const before = read(original)
    const input = read(mine)
    if (same(input, before)) return false
    const other = read(remote)
    if (!same(other, before) && !same(input, other)) conflicts.add(label)
    return true
  }
  function merge<K extends keyof TaskForm>(
    key: K,
    label: string,
    read: (draft: TaskDraft) => unknown,
  ) {
    if (takeLocal(label, read)) form[key] = local[key]
  }

  merge('name', '任务名称', (d) => d.name)
  merge('kind', '任务类型', (d) => d.kind)
  merge('account_id', '执行账号', (d) => d.account_id)
  merge('target', '目标对话', (d) => d.target)
  merge('enabled', '启停状态', (d) => d.enabled)
  // Steps have no persistent IDs. Merging by array index could reorder or duplicate actions.
  merge('steps', '执行步骤', (d) => d.steps)
  merge('include', '正文包含', (d) => d.match.include)
  merge('exclude', '正文排除', (d) => d.match.exclude)
  merge('button_mode', '按钮匹配方式', (d) => d.match.button_mode)
  merge('buttons', '按钮文字', (d) => d.match.buttons)
  merge('sender', '指定发送者', (d) => d.match.sender)
  merge('reply_text', '回复内容', (d) => d.reply.text)
  merge('daily_limit', '每日回复上限', (d) => d.reply.daily_limit)
  merge('retract_after', '自动撤回', (d) => d.reply.retract_after)
  if (original.schedule && mine.schedule && remote.schedule) {
    merge('time', '执行时间', (d) => d.schedule?.time)
    merge('timezone', '时区', (d) => d.schedule?.timezone)
  } else if (takeLocal('每日计划', (d) => d.schedule)) {
    form.scheduled = local.scheduled
    form.time = local.time
    form.timezone = local.timezone
  }

  if (mine.kind !== remote.kind) {
    // A type change can hide edits even if neither side touched the same input.
    const [selected, other] = form.kind === mine.kind ? [mine, remote] : [remote, mine]
    for (const key of hidden[selected.kind]) {
      if (!same(other[key], original[key]) && !same(other[key], selected[key])) {
        conflicts.add('任务类型')
        conflicts.add(sectionLabels[key])
        form.kind = mine.kind
      }
    }
    // Restore sections unavailable in the latest type. Keep shared sections merged.
    if (form.kind !== latest.kind) {
      if (latest.kind === 'reply') form.steps = local.steps
      if (form.kind === 'sign') {
        form.scheduled = local.scheduled
        form.time = local.time
        form.timezone = local.timezone
      }
      if (form.kind === 'reply') {
        form.reply_text = local.reply_text
        form.daily_limit = local.daily_limit
        form.retract_after = local.retract_after
      }
      if (latest.kind === 'sign') {
        form.include = local.include
        form.exclude = local.exclude
        form.buttons = local.buttons
        form.button_mode = local.button_mode
        form.sender = local.sender
      }
    }
  }
  return { form, conflicts: [...conflicts] }
}

export function activeTaskConflicts(conflicts: string[], baseline: TaskForm, current: TaskForm) {
  const before = toDraft(baseline)
  const after = toDraft(current)
  const changed = new Set<string>()
  for (const field of ['name', 'kind', 'account_id', 'target', 'enabled', 'steps'] as const) {
    if (!same(before[field], after[field])) changed.add(field)
  }
  for (const field of ['include', 'exclude', 'buttons', 'button_mode', 'sender'] as const) {
    if (!same(before.match[field], after.match[field])) changed.add(`match.${field}`)
  }
  for (const field of ['text', 'daily_limit', 'retract_after'] as const) {
    if (!same(before.reply[field], after.reply[field])) changed.add(`reply.${field}`)
  }
  if (!same(before.schedule, after.schedule)) {
    changed.add('schedule')
    if (before.schedule && after.schedule) {
      if (before.schedule.time !== after.schedule.time) changed.add('schedule.time')
      if (before.schedule.timezone !== after.schedule.timezone) changed.add('schedule.timezone')
    }
  }
  return conflicts.filter((label) => {
    const fields = conflictFields[label]
    return !fields || fields.some((field) => changed.has(field))
  })
}
