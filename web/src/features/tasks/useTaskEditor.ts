import { newIdentifier } from '../../lib/identifiers'
import { useRef, useState } from 'react'
import { endpointId, isRevisionConflict, request } from '../../lib/api'
import { useMutation } from '../../lib/hooks'
import { toDraft, toForm, validateForm } from '../../lib/taskForm'
import type { TaskForm } from '../../lib/taskForm'
import type { Account, Items, Task, TaskDraft } from '../../types'
import { activeTaskConflicts, mergeTaskForms, taskPatch } from './taskChanges'

function fieldKey(key: string) {
  const step = /^steps[.](\d+)/.exec(key)
  if (step) return `step-${step[1]}`
  if (key.startsWith('match.')) return key.split('.')[1]
  return key
    .replace('schedule.', '')
    .replace('reply.text', 'reply_text')
    .replace('reply.daily_limit', 'daily_limit')
    .replace('reply.retract_after', 'retract_after')
}

export function useTaskEditor(
  task: Task | undefined,
  accounts: Account[],
  timezone: string,
  onSaved: (task: Task) => void,
) {
  const [base, setBase] = useState(() => ({
    form: toForm(task, accounts.find((account) => account.enabled)?.id, timezone),
    revision: task?.revision,
  }))
  const [form, setForm] = useState(base.form)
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
  const activeOverlaps = overlaps === undefined ? undefined : activeTaskConflicts(overlaps, base.form, form)
  // A new editor means a new creation intent, even for an identical task.
  const creationKeys = useRef(new Map<string, string>())

  function update<K extends keyof TaskForm>(key: K, value: TaskForm[K]) {
    setForm((previous) => ({ ...previous, [key]: value }))
    setPreview(undefined)
    if (!conflict) mutation.clearError()
    setErrors((previous) => {
      const next = { ...previous }
      delete next[key]
      delete next.form
      return next
    })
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
    const invalid = validateForm(form)
    setErrors(invalid)
    if (Object.keys(invalid).length) return
    mutation.clearError()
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
            if (isRevisionConflict(error)) setOverlaps(undefined)
          }
          if (error.status === 422) {
            const fields = Object.fromEntries(
              Object.entries(error.fields).map(([key, message]) => [fieldKey(key), message]),
            )
            setErrors(Object.keys(fields).length ? fields : { form: error.message })
            setPreview(undefined)
          }
        },
      },
    )
  }

  return {
    form,
    update,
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
