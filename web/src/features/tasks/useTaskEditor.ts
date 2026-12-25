import { newIdentifier } from '../../lib/identifiers'
import { useEffect, useRef, useState } from 'react'
import { endpointId, isRevisionConflict, request } from '../../lib/api'
import { useMutation } from '../../lib/hooks'
import { toDraft, toForm, validateDestination, validateForm } from '../../lib/taskForm'
import type { TaskForm } from '../../lib/taskForm'
import type { Account, Items, Task, TaskDraft } from '../../types'
import { activeTaskConflicts, mergeTaskForms, taskPatch } from './taskChanges'
import { isActivityPreset, presetForm, type Preset } from './presets'

function fieldKey(key: string) {
  const packet = /^steps[.]\d+[.]packet[.](\w+)/.exec(key)
  if (packet) return 'packet_' + packet[1]
  const delay = /^steps[.](\d+)[.]delay_(max_)?seconds/.exec(key)
  if (delay) return `step-${delay[1]}-${delay[2] ? 'max' : 'delay'}`
  const timing = /^steps[.](\d+)[.](at|jitter_seconds)$/.exec(key)
  if (timing) return `step-${timing[1]}-${timing[2] === 'at' ? 'at' : 'jitter'}`
  const step = /^steps[.](\d+)/.exec(key)
  if (step) return `step-${step[1]}`
  if (key.startsWith('match.')) return key.split('.')[1]
  return key
    .replace('schedule.', '')
    .replace('reply.text', 'reply_text')
    .replace('reply.daily_limit', 'daily_limit')
    .replace('reply.retract_after', 'retract_after')
}

function clonedForm(source: Task, preferredAccountId: string, timezone: string): TaskForm {
  const form = toForm(source, preferredAccountId, timezone)
  const suffix = '（副本）'
  const baseName = source.name.endsWith(suffix)
    ? source.name
    : `${source.name.slice(0, 80 - suffix.length)}${suffix}`
  return {
    ...form,
    name: baseName,
    enabled: false,
  }
}

export function useTaskEditor(
  task: Task | undefined,
  accounts: Account[],
  timezone: string,
  onSaved: (task: Task) => void,
  preset?: Preset,
  duplicateFrom?: Task,
) {
  const preferred = accounts.find((a) => a.enabled && a.status === 'online')
  const [base, setBase] = useState(() => ({
    form: preset
      ? presetForm(preset, preferred?.id || '', timezone)
      : duplicateFrom && !task
        ? clonedForm(duplicateFrom, preferred?.id || '', timezone)
        : toForm(task, preferred?.id, timezone),
    revision: task?.revision,
  }))
  const [form, setForm] = useState(base.form)
  const [choosing, setChoosing] = useState(!!preset)

  useEffect(() => {
    if (task || duplicateFrom || !preferred || base.form.account_id || form.account_id) return
    const account_id = preferred.id
    setForm((current) => ({ ...current, account_id }))
    setBase((current) => ({ ...current, form: { ...current.form, account_id } }))
  }, [task, duplicateFrom, preferred?.id, base.form.account_id, form.account_id])

  const [preview, setPreview] = useState<TaskDraft>()
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [overlaps, setOverlaps] = useState<string[]>()
  const mutation = useMutation()
  const reload = useMutation()
  const conflict = !!task && isRevisionConflict(mutation.error)
  const busy = mutation.busy || reload.busy
  const missingAccount = !!form.account_id && !accounts.some((a) => a.id === form.account_id)
  const blocked = busy || conflict || missingAccount
  const dirty = JSON.stringify(form) !== JSON.stringify(base.form)
  const activeOverlaps =
    overlaps === undefined ? undefined : activeTaskConflicts(overlaps, base.form, form)
  const creationKeys = useRef(new Map<string, string>())

  function change(fields: Partial<TaskForm>) {
    setForm((previous) => ({ ...previous, ...fields }))
    setPreview(undefined)
    if (!conflict) mutation.clearError()
    setErrors((previous) => {
      const next = { ...previous }
      if ('kind' in fields) return {}
      for (const key of Object.keys(fields)) delete next[key]
      if ('steps' in fields || 'time' in fields || 'scheduled' in fields) {
        for (const key of Object.keys(next))
          if (key.startsWith('step-') || key.startsWith('packet_')) delete next[key]
      }
      delete next.form
      return next
    })
  }

  function update<K extends keyof TaskForm>(key: K, value: TaskForm[K]) {
    change({ [key]: value })
  }

  function editDestination() {
    setErrors({})
    setPreview(undefined)
    setChoosing(true)
  }

  function toggleEnabled(enabled: boolean) {
    setForm((current) => ({ ...current, enabled }))
    setPreview((current) => current && { ...current, enabled })
  }

  function reloadVersion() {
    if (!task || !conflict || busy) return
    void reload.run((signal) => request<Items<Task>>('/tasks', { signal }), {
      onSuccess: (data) => {
        const current = data.items.find((item) => item.id === task.id)
        if (!current) {
          setErrors({ form: '此任务已被删除。你的输入仍保留，可复制内容后关闭。' })
          return
        }
        const latest = toForm(current, '', timezone)
        const merged = mergeTaskForms(base.form, form, latest)
        setBase({ form: latest, revision: current.revision })
        setForm(merged.form)
        setOverlaps(merged.conflicts)
        setErrors({})
        setPreview(undefined)
        mutation.clearError()
      },
    })
  }

  function openPreview(event: React.FormEvent) {
    event.preventDefault()
    if (blocked || preview) return
    const invalid = choosing ? validateDestination(form) : validateForm(form)
    if (
      preset &&
      !accounts.some((a) => a.id === form.account_id && a.enabled && a.status === 'online')
    ) {
      invalid.account_id = '请在账号管理中连接账号，再选择在线账号。'
      setChoosing(true)
    }
    if (preset === 'reply' && !choosing && !form.include.trim())
      invalid.include = '请填写至少一个需要回复的关键词。'
    if (isActivityPreset(preset) && !choosing && !form.steps[0].value.trim())
      invalid['step-0'] = '请填写群消息上对应的按钮文字。'
    setErrors(invalid)
    if (Object.keys(invalid).length) return
    mutation.clearError()
    if (choosing) {
      setChoosing(false)
      return
    }
    setPreview(toDraft(form))
  }

  function save() {
    if (blocked || !preview) return
    void mutation.run(
      (signal) => {
        if (task)
          return request<Task>(`/tasks/${endpointId(task.id)}`, {
            method: 'PATCH',
            body: { revision: base.revision, ...taskPatch(base.form, preview) },
            signal,
          })
        const content = JSON.stringify(preview)
        const key = creationKeys.current.get(content) ?? newIdentifier()
        creationKeys.current.set(content, key)
        return request<Task>('/tasks', {
          method: 'POST',
          body: preview,
          idempotencyKey: key,
          signal,
        })
      },
      {
        onSuccess: onSaved,
        onError: (error) => {
          if (error.status === 409) {
            setPreview(undefined)
            if (preset) setChoosing(true)
            if (isRevisionConflict(error)) setOverlaps(undefined)
          }
          if (error.status === 422) {
            const fields = Object.fromEntries(
              Object.entries(error.fields).map(([key, message]) => [fieldKey(key), message]),
            )
            setErrors(Object.keys(fields).length ? fields : { form: error.message })
            if (preset && (fields.target || fields.account_id || fields.name)) setChoosing(true)
            setPreview(undefined)
          }
        },
      },
    )
  }

  return {
    form,
    change,
    update,
    choosing,
    editDestination,
    toggleEnabled,
    errors,
    dirty,
    missingAccount,
    busy,
    blocked,
    revision: base.revision,
    conflict,
    overlaps: activeOverlaps,
    reload,
    reloadVersion,
    mutation,
    preview,
    openPreview,
    back: () => setPreview(undefined),
    save,
  }
}
