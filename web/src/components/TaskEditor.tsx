import { useEffect, useRef, useState } from 'react'
import {
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  Check,
  Eye,
  Plus,
  RefreshCw,
  Save,
  Trash2,
} from 'lucide-react'
import { endpointId, request } from '../lib/api'
import { useMutation } from '../lib/hooks'
import { kindLabel } from '../lib/format'
import { toDraft, toForm, validateForm } from '../lib/taskForm'
import type { TaskForm } from '../lib/taskForm'
import type { Account, Items, Task, TaskKind } from '../types'
import { Badge, Button, Dialog, ErrorNotice, Field, Notice } from './ui'
import { TaskSummary } from './TaskSummary'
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

export function TaskEditor({
  task,
  accounts,
  timezone,
  onClose,
  onSaved,
}: {
  task?: Task
  accounts: Account[]
  timezone: string
  onClose: () => void
  onSaved: (task: Task) => void
}) {
  const [original] = useState(() =>
    toForm(task, accounts.find((account) => account.enabled)?.id, timezone),
  )
  const [form, setForm] = useState<TaskForm>(original)
  const [revision, setRevision] = useState(task?.revision)
  const [preview, setPreview] = useState(false)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [conflict, setConflict] = useState(false)
  const [reloaded, setReloaded] = useState(false)
  const [closing, setClosing] = useState(false)
  const mutation = useMutation()
  const reload = useMutation()
  const errorSummary = useRef<HTMLDivElement>(null)
  const dirty = JSON.stringify(form) !== JSON.stringify(original)
  useEffect(() => {
    if (Object.keys(errors).length) errorSummary.current?.focus()
  }, [errors])
  useEffect(() => {
    if (!dirty) return
    const protect = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [dirty])
  const update = <K extends keyof TaskForm>(key: K, value: TaskForm[K]) => {
    setForm((previous) => ({ ...previous, [key]: value }))
    setPreview(false)
    setClosing(false)
    setErrors((previous) => {
      const next = { ...previous }
      delete next[key]
      return next
    })
  }
  const inputA11y = (key: string) => ({
    id: `task-${key}`,
    'aria-invalid': !!errors[key],
    'aria-describedby': errors[key] ? `task-${key}-error` : undefined,
  })
  const close = () => {
    if (dirty) setClosing(true)
    else onClose()
  }
  const reloadVersion = () =>
    void reload.run((signal) => request<Items<Task>>('/tasks', { signal }), {
      onSuccess: (data) => {
        const current = data.items.find((item) => item.id === task?.id)
        if (!current) {
          setErrors({ form: '此任务已被删除。你的输入仍保留，可复制内容后关闭。' })
          return
        }
        setRevision(current.revision)
        setConflict(false)
        setReloaded(true)
        setPreview(false)
        mutation.clearError()
      },
    })
  const submit = (event: React.FormEvent) => {
    event.preventDefault()
    if (mutation.busy || reload.busy || conflict) return
    const invalid = validateForm(form)
    setErrors(invalid)
    if (Object.keys(invalid).length) {
      setPreview(false)
      return
    }
    if (!preview) {
      setPreview(true)
      return
    }
    const draft = toDraft(form)
    void mutation.run(
      (signal) =>
        request<Task>(task ? `/tasks/${endpointId(task.id)}` : '/tasks', {
          method: task ? 'PATCH' : 'POST',
          body: task ? { ...draft, revision } : draft,
          signal,
        }),
      {
        onSuccess: onSaved,
        onError: (error) => {
          if (error.status === 409) {
            setConflict(true)
            setPreview(false)
          }
          if (error.status === 422) {
            const fields = Object.fromEntries(
              Object.entries(error.fields).map(([key, message]) => [fieldKey(key), message]),
            )
            setErrors(Object.keys(fields).length ? fields : { form: error.message })
            setPreview(false)
          }
        },
      },
    )
  }
  const move = (index: number, direction: number) => {
    const steps = [...form.steps]
    ;[steps[index], steps[index + direction]] = [steps[index + direction], steps[index]]
    update('steps', steps)
  }
  const selectedAccountMissing =
    !!form.account_id && !accounts.some((account) => account.id === form.account_id)
  return (
    <Dialog
      title={preview ? '检查并保存任务' : task ? '编辑任务' : '创建新任务'}
      eyebrow={task ? `任务配置 · 版本 ${revision}` : 'TASK BUILDER'}
      wide
      onClose={close}
      closeDisabled={mutation.busy || reload.busy}
    >
      <form onSubmit={submit} noValidate>
        <div className="dialog-body editor-body">
          <div className="editor-progress">
            <span className={!preview ? 'active' : 'complete'}>
              <span>{preview ? <Check size={13} aria-hidden="true" /> : '1'}</span>编排任务
            </span>
            <span className="progress-line" />
            <span className={preview ? 'active' : ''}>
              <span>2</span>摘要确认
            </span>
          </div>
          <ErrorNotice error={mutation.error} />
          <ErrorNotice error={reload.error} />
          {conflict && (
            <Notice tone="warning">
              <p>其他操作已更新任务。你的所有输入已保留；重新读取版本后，检查摘要再保存。</p>
              <Button icon={RefreshCw} busy={reload.busy} onClick={reloadVersion}>
                重新加载版本，保留我的输入
              </Button>
            </Notice>
          )}
          {reloaded && (
            <Notice tone="success">
              已读取最新版本 {revision}，表单保持你的输入。保存会覆盖此版本的配置，请检查后确认。
            </Notice>
          )}
          {Object.keys(errors).length > 0 && (
            <div className="error-summary" tabIndex={-1} ref={errorSummary} role="alert">
              <strong>请检查以下内容</strong>
              <ul>
                {Object.entries(errors).map(([key, message]) => (
                  <li key={key}>
                    <button
                      type="button"
                      onClick={() => document.getElementById(`task-${key}`)?.focus()}
                    >
                      {message}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {preview ? (
            <>
              <TaskSummary task={toDraft(form)} accounts={accounts} />
              {form.enabled && (
                <Notice tone="warning">
                  {form.kind === 'sign'
                    ? form.scheduled
                      ? '保存后任务即为启用状态，每日计划会开始生效。'
                      : '保存后任务即为启用状态，可手动确认执行。'
                    : '保存后任务即为启用状态，消息监听和匹配事件执行会立即生效。'}
                </Notice>
              )}
              <Notice>
                {form.kind === 'sign' && form.scheduled
                  ? '每日计划按任务时区去重，同一天的手动与定时执行共用一次预留。'
                  : form.kind === 'sign'
                    ? '此任务没有每日计划，每次新确认都可以发起一次执行。'
                    : '此任务由匹配事件触发，保存后可在详情中试算匹配规则。'}
              </Notice>
            </>
          ) : (
            <fieldset className="editor-fields" disabled={mutation.busy}>
              <section className="form-section">
                <div className="form-section-title">
                  <span>01</span>
                  <h3>基本信息</h3>
                </div>
                <Field label="任务名称 *" htmlFor="task-name" error={errors.name}>
                  <input
                    {...inputA11y('name')}
                    autoFocus
                    value={form.name}
                    maxLength={80}
                    placeholder="例如：每天的第一件小事"
                    onChange={(event) => update('name', event.target.value)}
                  />
                </Field>
                <fieldset className="kind-picker">
                  <legend>任务类型</legend>
                  <div className="kind-options">
                    {(['sign', 'monitor', 'reply'] as TaskKind[]).map((kind) => (
                      <label key={kind} className={form.kind === kind ? 'selected' : ''}>
                        <input
                          type="radio"
                          name="task-kind"
                          value={kind}
                          checked={form.kind === kind}
                          onChange={() => update('kind', kind)}
                        />
                        <strong>{kindLabel[kind]}</strong>
                        <small>
                          {kind === 'sign'
                            ? '手动或每日计划'
                            : kind === 'monitor'
                              ? '匹配消息后执行步骤'
                              : '匹配消息后自动回复'}
                        </small>
                      </label>
                    ))}
                  </div>
                </fieldset>
                <div className="form-grid">
                  <Field label="执行账号 *" htmlFor="task-account_id" error={errors.account_id}>
                    <select
                      {...inputA11y('account_id')}
                      value={form.account_id}
                      onChange={(event) => update('account_id', event.target.value)}
                    >
                      <option value="">请选择账号</option>
                      {selectedAccountMissing && (
                        <option value={form.account_id}>原账号已不可用</option>
                      )}
                      {accounts.map((account) => (
                        <option key={account.id} value={account.id}>
                          {account.name}
                          {!account.enabled
                            ? ' · 已停用'
                            : account.status !== 'online'
                              ? ' · 未在线'
                              : ''}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Field
                    label="目标对话 *"
                    htmlFor="task-target"
                    error={errors.target}
                    hint="使用 @用户名 或对话 ID"
                  >
                    <input
                      {...inputA11y('target')}
                      value={form.target}
                      placeholder="@example_bot"
                      onChange={(event) => update('target', event.target.value)}
                    />
                  </Field>
                </div>
                {!accounts.length && (
                  <Notice tone="warning">
                    还没有可用账号。请先到账号页面添加账号，再创建任务。
                  </Notice>
                )}
                <label className="check-row">
                  <input
                    type="checkbox"
                    checked={form.enabled}
                    onChange={(event) => update('enabled', event.target.checked)}
                  />
                  <span>
                    <strong>保存后启用</strong>
                    <small>停用任务不会发起新的执行。</small>
                  </span>
                </label>
              </section>
              {form.kind === 'sign' && (
                <section className="form-section">
                  <div className="form-section-title">
                    <span>02</span>
                    <h3>每日计划</h3>
                    <Badge>可选</Badge>
                  </div>
                  <label className="check-row">
                    <input
                      type="checkbox"
                      checked={form.scheduled}
                      onChange={(event) => update('scheduled', event.target.checked)}
                    />
                    <span>
                      <strong>每天在指定时间运行</strong>
                      <small>关闭后仅通过手动确认执行。</small>
                    </span>
                  </label>
                  {form.scheduled && (
                    <div className="form-grid">
                      <Field label="执行时间" htmlFor="task-time" error={errors.time}>
                        <input
                          {...inputA11y('time')}
                          type="time"
                          value={form.time}
                          onChange={(event) => update('time', event.target.value)}
                        />
                      </Field>
                      <Field label="IANA 时区" htmlFor="task-timezone" error={errors.timezone}>
                        <input
                          {...inputA11y('timezone')}
                          list="timezones"
                          value={form.timezone}
                          onChange={(event) => update('timezone', event.target.value)}
                        />
                        <datalist id="timezones">
                          <option value="Asia/Shanghai" />
                          <option value="Asia/Hong_Kong" />
                          <option value="Asia/Tokyo" />
                          <option value="UTC" />
                          <option value="America/New_York" />
                          <option value="Europe/London" />
                        </datalist>
                      </Field>
                    </div>
                  )}
                </section>
              )}
              {form.kind !== 'sign' && (
                <section className="form-section">
                  <div className="form-section-title">
                    <span>02</span>
                    <h3>消息匹配</h3>
                  </div>
                  <p className="section-help">
                    每行填写一个条件，最多 40 项，每项最多 120
                    字。正文包含满足任意一项即可；排除条件均不能出现，按钮须完整文字精确且唯一匹配。留空表示不限制。保存后可以使用消息试算确认规则。
                  </p>
                  <div className="form-grid">
                    <Field
                      label="正文包含"
                      htmlFor="task-include"
                      error={errors.include}
                      hint="每行一个关键词"
                    >
                      <textarea
                        id="task-include"
                        rows={3}
                        value={form.include}
                        placeholder="例如：签到成功"
                        onChange={(event) => update('include', event.target.value)}
                      />
                    </Field>
                    <Field
                      label="正文排除"
                      htmlFor="task-exclude"
                      error={errors.exclude}
                      hint="每行一个关键词"
                    >
                      <textarea
                        id="task-exclude"
                        rows={3}
                        value={form.exclude}
                        placeholder="例如：活动已结束"
                        onChange={(event) => update('exclude', event.target.value)}
                      />
                    </Field>
                    <Field
                      label="按钮文字"
                      htmlFor="task-buttons"
                      error={errors.buttons}
                      hint="每行一个完整按钮文字"
                    >
                      <textarea
                        id="task-buttons"
                        rows={2}
                        value={form.buttons}
                        placeholder="例如：立即参与"
                        onChange={(event) => update('buttons', event.target.value)}
                      />
                    </Field>
                    <Field
                      label="指定发送者"
                      htmlFor="task-sender"
                      error={errors.sender}
                      hint="可选，使用发送者 ID 或用户名"
                    >
                      <input
                        id="task-sender"
                        value={form.sender}
                        placeholder="不限发送者"
                        onChange={(event) => update('sender', event.target.value)}
                      />
                    </Field>
                  </div>
                </section>
              )}
              {form.kind !== 'reply' ? (
                <section className="form-section">
                  <div className="form-section-title">
                    <span>03</span>
                    <h3>执行步骤</h3>
                    <Badge>{form.steps.length} 步</Badge>
                  </div>
                  <p className="section-help">
                    最多 20 步；单次等待 0–3600 秒，累计最多 7200
                    秒。签到的点击步骤前必须有发送指令：仅支持私聊 Bot
                    明确回复本次指令的唯一回调按钮，群内、无关联或 URL
                    按钮不会点击。监听可以直接点击事件原消息中的唯一回调按钮。
                  </p>
                  {errors.steps && (
                    <p id="task-steps" tabIndex={-1} className="field-error" role="alert">
                      {errors.steps}
                    </p>
                  )}
                  <div className="step-editor">
                    {form.steps.map((step, index) => (
                      <div key={step.id} className="step-edit-row">
                        <span className="step-number">{index + 1}</span>
                        <div className="step-edit-fields">
                          <label className="sr-only" htmlFor={`step-type-${step.id}`}>
                            第 {index + 1} 步类型
                          </label>
                          <select
                            id={`step-type-${step.id}`}
                            value={step.type}
                            onChange={(event) =>
                              update(
                                'steps',
                                form.steps.map((item, at) =>
                                  at === index
                                    ? {
                                        ...item,
                                        type: event.target.value as typeof step.type,
                                        value: '',
                                      }
                                    : item,
                                ),
                              )
                            }
                          >
                            <option value="send">发送消息</option>
                            <option value="wait">等待</option>
                            <option value="click">点击按钮</option>
                          </select>
                          <Field
                            label={
                              step.type === 'wait'
                                ? '等待秒数'
                                : step.type === 'send'
                                  ? '消息内容'
                                  : '按钮文字'
                            }
                            htmlFor={`task-step-${index}`}
                            error={errors[`step-${index}`]}
                          >
                            {step.type === 'send' ? (
                              <textarea
                                {...inputA11y(`step-${index}`)}
                                rows={2}
                                value={step.value}
                                placeholder="要发送的消息或命令"
                                onChange={(event) =>
                                  update(
                                    'steps',
                                    form.steps.map((item, at) =>
                                      at === index ? { ...item, value: event.target.value } : item,
                                    ),
                                  )
                                }
                              />
                            ) : (
                              <input
                                {...inputA11y(`step-${index}`)}
                                type={step.type === 'wait' ? 'number' : 'text'}
                                min={step.type === 'wait' ? 0 : undefined}
                                step={step.type === 'wait' ? 'any' : undefined}
                                value={step.value}
                                placeholder={
                                  step.type === 'wait' ? '例如：2' : '需要精确匹配的完整文字'
                                }
                                onChange={(event) =>
                                  update(
                                    'steps',
                                    form.steps.map((item, at) =>
                                      at === index ? { ...item, value: event.target.value } : item,
                                    ),
                                  )
                                }
                              />
                            )}
                          </Field>
                        </div>
                        <div className="step-edit-actions">
                          <Button
                            variant="ghost"
                            className="icon-button"
                            icon={ArrowUp}
                            aria-label={`上移第 ${index + 1} 步`}
                            disabled={index === 0}
                            onClick={() => move(index, -1)}
                          />
                          <Button
                            variant="ghost"
                            className="icon-button"
                            icon={ArrowDown}
                            aria-label={`下移第 ${index + 1} 步`}
                            disabled={index === form.steps.length - 1}
                            onClick={() => move(index, 1)}
                          />
                          <Button
                            variant="ghost"
                            className="icon-button danger-text"
                            icon={Trash2}
                            aria-label={`删除第 ${index + 1} 步`}
                            onClick={() =>
                              update(
                                'steps',
                                form.steps.filter((_, at) => at !== index),
                              )
                            }
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                  <Button
                    icon={Plus}
                    disabled={form.steps.length >= 20}
                    onClick={() =>
                      update('steps', [
                        ...form.steps,
                        { id: crypto.randomUUID(), type: 'send', value: '' },
                      ])
                    }
                  >
                    添加步骤
                  </Button>
                </section>
              ) : (
                <section className="form-section">
                  <div className="form-section-title">
                    <span>03</span>
                    <h3>回复与频率</h3>
                  </div>
                  <Field label="回复内容 *" htmlFor="task-reply_text" error={errors.reply_text}>
                    <textarea
                      {...inputA11y('reply_text')}
                      rows={4}
                      value={form.reply_text}
                      placeholder="输入发送给对方的回复"
                      maxLength={4096}
                      onChange={(event) => update('reply_text', event.target.value)}
                    />
                  </Field>
                  <div className="form-grid">
                    <Field
                      label="每日回复上限"
                      htmlFor="task-daily_limit"
                      error={errors.daily_limit}
                    >
                      <input
                        {...inputA11y('daily_limit')}
                        type="number"
                        min={1}
                        max={1000}
                        step={1}
                        value={form.daily_limit}
                        onChange={(event) => update('daily_limit', event.target.value)}
                      />
                    </Field>
                    <Field
                      label="自动撤回（秒）"
                      htmlFor="task-retract_after"
                      error={errors.retract_after}
                      hint="0 表示立即撤回；可填小数，最多 86400 秒。留空不撤回。"
                    >
                      <input
                        {...inputA11y('retract_after')}
                        type="number"
                        min={0}
                        max={86400}
                        step="any"
                        value={form.retract_after}
                        placeholder="不撤回"
                        onChange={(event) => update('retract_after', event.target.value)}
                      />
                    </Field>
                  </div>
                </section>
              )}
            </fieldset>
          )}
          {closing && (
            <Notice tone="warning">
              <p>还有未保存的修改。关闭会丢弃这些输入。</p>
              <div className="inline-actions">
                <Button variant="danger" onClick={onClose}>
                  放弃修改
                </Button>
                <Button onClick={() => setClosing(false)}>继续编辑</Button>
              </div>
            </Notice>
          )}
        </div>
        <div className="dialog-footer">
          <Button
            variant="ghost"
            icon={preview ? ArrowLeft : undefined}
            onClick={() => (preview ? setPreview(false) : close())}
            disabled={mutation.busy}
          >
            {preview ? '返回编辑' : '取消'}
          </Button>
          <Button
            type="submit"
            variant="primary"
            icon={preview ? Save : Eye}
            busy={mutation.busy}
            disabled={conflict || reload.busy || !!errors.form || selectedAccountMissing}
          >
            {preview ? '确认保存' : '预览任务摘要'}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
