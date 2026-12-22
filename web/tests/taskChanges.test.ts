import { describe, expect, it } from 'vitest'
import { activeTaskConflicts, mergeTaskForms, taskPatch } from '../src/features/tasks/taskChanges'
import { toDraft, toForm } from '../src/lib/taskForm'
import type { TaskForm } from '../src/lib/taskForm'

function sign(): TaskForm {
  return {
    ...toForm(undefined, 'account'),
    target: '@test_bot',
    name: '签到',
    steps: [{ id: crypto.randomUUID(), type: 'send', value: '/sign' }],
  }
}

describe('任务配置三方合并', () => {
  it('本地改用最新值后移除对应冲突提示，其他冲突仍保留', () => {
    const base = sign()
    const latest = { ...base, name: '外部名称', target: '@external_bot' }
    const local = { ...base, name: '本地名称', target: '@local_bot' }
    const merged = mergeTaskForms(base, local, latest)

    expect(merged.conflicts).toEqual(['任务名称', '目标对话'])
    expect(activeTaskConflicts(merged.conflicts, latest, { ...merged.form, name: latest.name }))
      .toEqual(['目标对话'])
    expect(activeTaskConflicts(merged.conflicts, latest, {
      ...merged.form, name: latest.name, target: latest.target,
    })).toEqual([])
  })

  it('忽略步骤的临时 ID 和修剪后相同的值，双方改成相同内容时无需覆盖', () => {
    const base = sign()
    const local = { ...sign(), target: ' @updated_bot ', name: ' 签到 ' }
    const latest = { ...sign(), target: '@updated_bot', name: '新名称' }
    const { form, conflicts } = mergeTaskForms(base, local, latest)
    expect(conflicts).toEqual([])
    expect(form.name).toBe('新名称')
    expect(taskPatch(latest, toDraft(form))).toEqual({})
  })

  it('双方调整每日时间和时区时合并到同一计划，保留停用状态', () => {
    const base = { ...sign(), scheduled: true }
    const latest = { ...base, enabled: false, timezone: 'UTC' }
    const { form, conflicts } = mergeTaskForms(base, { ...base, time: '11:30' }, latest)
    expect(form.enabled).toBe(false)
    expect(conflicts).toEqual([])
    expect(taskPatch(latest, toDraft(form))).toEqual({
      schedule: { time: '11:30', timezone: 'UTC' },
    })
  })

  it('双方修改执行步骤时不按索引拼接两份动作', () => {
    const base = sign()
    const local = {
      ...base,
      steps: [...base.steps, { id: 'l', type: 'click' as const, value: '签到' }],
    }
    const latest = { ...base, steps: [{ id: 'r', type: 'send' as const, value: '/other' }] }
    const { form, conflicts } = mergeTaskForms(base, local, latest)
    expect(conflicts).toContain('执行步骤')
    expect(toDraft(form).steps).toEqual([
      { type: 'send', text: '/sign' },
      { type: 'click', text: '签到' },
    ])
  })

  it('对方切为自动回复时，本地已修改的发送步骤仍可见，明确提示类型冲突', () => {
    const base = sign()
    const local = { ...base, steps: [{ id: 'l', type: 'send' as const, value: '/changed' }] }
    const latest: TaskForm = {
      ...base,
      kind: 'reply',
      reply_text: '自动回复',
      steps: [],
      enabled: false,
      target: '@new_bot',
    }
    const { form, conflicts } = mergeTaskForms(base, local, latest)
    expect(conflicts).toContain('任务类型')
    expect(toDraft(form)).toMatchObject({
      kind: 'sign',
      steps: [{ type: 'send', text: '/changed' }],
      enabled: false,
      target: '@new_bot',
    })
  })

  it('只改名称时接受对方切换的新类型和所有相关配置', () => {
    const base = sign()
    const latest: TaskForm = { ...base, kind: 'reply', reply_text: '新回复', steps: [] }
    const { form, conflicts } = mergeTaskForms(base, { ...base, name: '新任务名' }, latest)
    expect(conflicts).toEqual([])
    expect(toDraft(form)).toMatchObject({ kind: 'reply', reply: { text: '新回复' }, steps: [] })
    expect(taskPatch(latest, toDraft(form))).toEqual({ name: '新任务名' })
  })

  it('切换类型不能静默清除另一方新加的计划，兼容的步骤仍按字段合并', () => {
    const base = sign()
    const local: TaskForm = { ...base, kind: 'monitor' }
    const latest = { ...base, scheduled: true, steps: [{ ...base.steps[0], value: '/remote' }] }
    const { form, conflicts } = mergeTaskForms(base, local, latest)
    expect(conflicts).toContain('任务类型')
    expect(conflicts).toContain('每日计划')
    expect(toDraft(form)).toMatchObject({ kind: 'monitor', steps: [{ text: '/remote' }] })
  })
})
