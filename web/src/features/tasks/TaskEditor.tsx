import { useEffect, useRef, useState } from 'react'
import { Check, Eye, Pencil, RefreshCw, Undo2, X } from 'lucide-react'
import { TaskEditorActions } from './TaskEditorActions'
import { TaskWriteError } from './TaskWriteError'
import { useTaskEditor } from './useTaskEditor'
import { normalizeTarget } from '../../lib/taskForm'
import type { Account, Task } from '../../types'
import { Button, Dialog, ErrorNotice, Field, Icon, Notice } from '../../components/ui'
import { TaskSummary } from './TaskSummary'
import { TelegramPreview } from './TelegramPreview'
import { AccountPrompt } from './TaskPresets'
import { TargetPicker, type TargetChoice } from './TargetPicker'
import { GuidedRules, PacketFields } from './GuidedRules'
import { SignSequence, supportsSignSequence } from './SignSequence'
import { KindPicker, MatchFields, ReplyFields, ScheduleFields, StepFields } from './TaskFields'
import { DraftTrial } from './MessageSample'
import { activityOf, isPacketTask, presets, taskKindLabel, type Preset } from './presets'

interface TaskEditorProps {
  task?: Task
  preset?: Preset
  duplicateFrom?: Task
  tasks: Task[]
  accounts: Account[]
  timezone: string
  onClose: () => void
  onSaved: (task: Task) => void
}

export function TaskEditor({
  task,
  preset,
  duplicateFrom,
  tasks,
  accounts,
  timezone,
  onClose,
  onSaved,
}: TaskEditorProps) {
  const editor = useTaskEditor(task, accounts, timezone, onSaved, preset, duplicateFrom)
  const {
    form,
    update,
    change,
    errors,
    dirty,
    missingAccount,
    busy,
    blocked,
    revision,
    conflict,
    overlaps,
    reload,
    reloadVersion,
    mutation,
    preview,
    openPreview,
    back,
    save,
    choosing,
  } = editor
  const [batchOpen, setBatchOpen] = useState(false)
  const [mobilePane, setMobilePane] = useState<'form' | 'preview'>('form')
  const fields = { form, update, change, errors, onBatchChange: setBatchOpen }
  const account = accounts.find((item) => item.id === form.account_id)
  const [selected, setSelected] = useState<TargetChoice>()
  const choice =
    selected?.accountId === form.account_id && selected.id === form.target ? selected : undefined
  const [dismissed, setDismissed] = useState(false)
  const [advanced, setAdvanced] = useState(false)
  const sourceTask = task ?? duplicateFrom
  const simpleSign =
    sourceTask?.kind === 'sign' && form.kind === 'sign' && !advanced && supportsSignSequence(form.steps)
  const linked =
    sourceTask &&
    form.kind === 'monitor' &&
    !advanced &&
    (isPacketTask(sourceTask) || form.steps[0]?.packet) &&
    form.steps.length === 1 &&
    form.steps[0].type === 'click' &&
    form.buttons.trim() === form.steps[0].value
  const errorSummary = useRef<HTMLDivElement>(null)
  const progress = useRef<HTMLOListElement>(null)
  const labels = preset ? ['选择对话', '设置规则', '确认保存'] : ['配置任务', '确认保存']
  const stage = preview ? labels.length - 1 : preset && !choosing ? 1 : 0
  const otherMonitor =
    preview?.kind === 'monitor' &&
    tasks.find(
      (item) =>
        item.enabled &&
        item.id !== task?.id &&
        item.kind === preview.kind &&
        item.account_id === preview.account_id &&
        item.target === preview.target,
    )

  const showErrors = Object.keys(errors).length > 0
  useEffect(() => {
    const dialog = progress.current?.closest('dialog')
    if (dialog) dialog.scrollTop = 0
    setMobilePane('form')
    const focusTarget = errorSummary.current ?? progress.current
    focusTarget?.focus({ preventScroll: true })
  }, [stage, dismissed])

  useEffect(() => {
    if (mutation.error || reload.error) progress.current?.scrollIntoView({ block: 'start' })
  }, [mutation.error, reload.error])

  useEffect(() => {
    if (!dirty || dismissed) return
    const protect = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [dirty, dismissed])

  function close() {
    if (busy) return
    if (dirty) setDismissed(true)
    else onClose()
  }

  function changeTarget(value: string, title?: string) {
    setSelected(title ? { id: value, accountId: form.account_id, title } : undefined)
    const autoName =
      preset &&
      (!form.name ||
        form.name === presets[preset].title ||
        (choice && form.name === `${choice.title} · ${presets[preset].title}`.slice(0, 80)))
    change({
      target: value,
      ...(autoName
        ? {
            name: title
              ? `${title} · ${presets[preset].title}`.slice(0, 80)
              : presets[preset].title,
          }
        : {}),
    })
  }

  if (dismissed)
    return (
      <div className="draft-recovery" role="status">
        <span>修改未保存</span>
        <Button variant="ghost" icon={Undo2} onClick={() => setDismissed(false)}>
          恢复草稿
        </Button>
        <Button
          variant="ghost"
          className="icon-button"
          icon={X}
          aria-label="丢弃草稿"
          onClick={onClose}
        />
      </div>
    )

  return (
    <Dialog
      title={
        preview
          ? '检查并保存任务'
          : task
            ? '编辑任务'
            : duplicateFrom
              ? '复制并创建任务'
              : preset
                ? presets[preset].title
                : '自定义任务'
      }
      xl
      onClose={close}
      closeDisabled={busy}
    >
      <form
        onSubmit={(event) => {
          if (batchOpen) {
            event.preventDefault()
            return
          }
          openPreview(event)
          requestAnimationFrame(() => errorSummary.current?.focus())
        }}
        noValidate
        className="task-editor"
      >
        <div className="dialog-body editor-body">
          <div className="editor-top-bar">
            <ol
              className="editor-progress"
              aria-label="配置进度"
              data-dialog-focus
              ref={progress}
              tabIndex={-1}
            >
              {labels.map((label, index) => (
                <li
                  key={label}
                  aria-current={stage === index ? 'step' : undefined}
                  className={stage > index ? 'complete' : undefined}
                >
                  <span>{stage > index ? <Icon icon={Check} size={13} /> : index + 1}</span>
                  {label}
                </li>
              ))}
            </ol>
            <div className="editor-mobile-switch segmented-tabs" role="tablist" aria-label="编辑器视图切换">
              <button
                type="button"
                role="tab"
                aria-selected={mobilePane === 'form'}
                className={`segmented-tab ${mobilePane === 'form' ? 'active' : ''}`}
                onClick={() => setMobilePane('form')}
              >
                <Icon icon={Pencil} size={14} />
                配置表单
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mobilePane === 'preview'}
                className={`segmented-tab ${mobilePane === 'preview' ? 'active' : ''}`}
                onClick={() => setMobilePane('preview')}
              >
                <Icon icon={Eye} size={14} />
                消息预览
              </button>
            </div>
          </div>

          <div className={`editor-split pane-${mobilePane}`}>
            <div className="editor-pane-form">
              <TaskWriteError error={mutation.error} />
              {!task && mutation.error?.status === 0 && (
                <Notice tone="warning">
                  创建结果尚未确认。保持内容不变可重试同一次创建。修改内容会发起新的创建，请先核对任务列表。
                </Notice>
              )}
              <ErrorNotice error={reload.error} />
              {conflict && (
                <Notice tone="warning">
                  <p>其他操作已更新任务。请加载最新版本，合并修改后重新预览。</p>
                  <Button icon={RefreshCw} busy={reload.busy} onClick={reloadVersion}>
                    重新加载版本，保留我的输入
                  </Button>
                </Notice>
              )}
              {overlaps && (
                <Notice tone={overlaps.length ? 'warning' : 'success'}>
                  {overlaps.length ? (
                    <div role="alert">
                      <strong>双方的修改有冲突（{overlaps.join('、')}）</strong>
                      已保留你的输入，并合并版本 {revision} 的其他改动。
                      {preview
                        ? '请核对摘要，确认保存将采用这里的设置。'
                        : '请检查冲突字段并重新预览。'}
                    </div>
                  ) : (
                    <>
                      已合并版本 {revision} 的改动。{preview ? '请核对后确认保存。' : '请重新预览。'}
                    </>
                  )}
                </Notice>
              )}
              {showErrors && (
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
                  <TaskSummary task={preview} accounts={accounts} targetTitle={choice?.title} />
                  {otherMonitor && (
                    <Notice tone="warning">
                      这个账号还在用「{otherMonitor.name}
                      」监听同一对话。如果两项规则同时命中，同一条消息只会触发其中一项。
                    </Notice>
                  )}
                  {preview.kind !== 'sign' && <DraftTrial task={preview} />}
                  {missingAccount && (
                    <Notice tone="warning">原账号已不可用，请返回编辑选择其他账号。</Notice>
                  )}
                  {form.enabled ? (
                    <Notice tone="warning">
                      {form.kind === 'sign'
                        ? form.scheduled
                          ? '保存后任务即为启用状态。每日按计划签到，手动执行和定时执行每天合计一次。'
                          : '保存后任务即为启用状态。手动点击「执行一次」并确认后才会发送。'
                        : '保存后任务即为启用状态。新消息或编辑消息命中后，将按配置的步骤和延迟执行。'}
                    </Notice>
                  ) : (
                    <Notice>保存为停用后，可在任务详情中打开开关启用。</Notice>
                  )}
                </>
              ) : (
                <fieldset className="editor-fields" disabled={busy}>
                  {(!preset || choosing) && (
                    <>
                      {!preset && <KindPicker {...fields} />}
                      <div className="form-grid">
                        <Field label="任务名称 *" htmlFor="task-name" error={errors.name}>
                          <input
                            value={form.name}
                            maxLength={80}
                            placeholder="例如：学习群每日签到"
                            onChange={(event) => update('name', event.target.value)}
                          />
                        </Field>
                        <Field label="执行账号 *" htmlFor="task-account_id" error={errors.account_id}>
                          <select
                            value={form.account_id}
                            onChange={(event) => {
                              changeTarget('')
                              update('account_id', event.target.value)
                            }}
                          >
                            <option value="">请选择账号</option>
                            {missingAccount && <option value={form.account_id}>原账号已不可用</option>}
                            {accounts.map((item) => (
                              <option key={item.id} value={item.id}>
                                {item.name}
                                {!item.enabled
                                  ? ' · 已停用'
                                  : item.status !== 'online'
                                    ? ' · 未在线'
                                    : ''}
                              </option>
                            ))}
                          </select>
                        </Field>
                      </div>
                      {!accounts.some((a) => a.enabled && a.status === 'online') && <AccountPrompt />}
                      {missingAccount && (
                        <Notice tone="warning">原账号已不可用，请重新选择执行账号。</Notice>
                      )}
                      <TargetPicker
                        key={form.account_id}
                        guided={!!preset}
                        account={account}
                        value={form.target}
                        choice={choice}
                        error={errors.target}
                        onChange={changeTarget}
                      />
                    </>
                  )}
                  {preset ? (
                    !choosing && (
                      <>
                        <div className="rules-destination">
                          <span>
                            {account?.name} →{' '}
                            <strong>{choice?.title || normalizeTarget(form.target)}</strong>
                          </span>
                          <Button variant="ghost" disabled={batchOpen} onClick={editor.editDestination}>
                            更换对话
                          </Button>
                        </div>
                        {missingAccount && (
                          <Notice tone="warning">原账号已不可用，请返回上一步选择其他账号。</Notice>
                        )}
                        <GuidedRules preset={preset} {...fields} />
                      </>
                    )
                  ) : (
                    <>
                      {simpleSign ? (
                        <section className="form-section">
                          <div className="form-section-title">
                            <h3>签到消息和间隔</h3>
                            <Button
                              variant="ghost"
                              disabled={batchOpen}
                              onClick={() => setAdvanced(true)}
                            >
                              高级步骤
                            </Button>
                          </div>
                          <SignSequence {...fields} />
                          <ScheduleFields {...fields} />
                        </section>
                      ) : linked ? (
                        <section className="form-section">
                          <div className="form-section-title">
                            <h3>{taskKindLabel(sourceTask)}</h3>
                            {!form.steps[0].packet && (
                              <Button variant="ghost" onClick={() => setAdvanced(true)}>
                                分别编辑条件和步骤
                              </Button>
                            )}
                          </div>
                          <PacketFields {...fields} activity={activityOf(sourceTask)} />
                        </section>
                      ) : (
                        <>
                          <section className="form-section">
                            <h3>{form.kind === 'sign' ? '每日计划' : '消息匹配'}</h3>
                            {form.kind === 'sign' ? (
                              <ScheduleFields {...fields} />
                            ) : (
                              <MatchFields {...fields} />
                            )}
                          </section>
                          <section className="form-section">
                            <h3>{form.kind === 'reply' ? '回复与频率' : '执行步骤'}</h3>
                            {form.kind === 'reply' ? (
                              <ReplyFields {...fields} />
                            ) : (
                              <StepFields {...fields} />
                            )}
                          </section>
                        </>
                      )}
                      <label className="check-row enable-option">
                        <input
                          type="checkbox"
                          checked={form.enabled}
                          onChange={(event) => update('enabled', event.target.checked)}
                        />
                        <span>
                          <strong>保存后启用</strong>
                          <small>关闭后只保存配置。</small>
                        </span>
                      </label>
                    </>
                  )}
                </fieldset>
              )}
            </div>

            <aside className="editor-pane-preview">
              <TelegramPreview form={form} account={account} targetTitle={choice?.title} />
            </aside>
          </div>
        </div>
        <TaskEditorActions
          batchOpen={batchOpen}
          reviewing={!!preview}
          choosing={choosing}
          busy={busy}
          blocked={blocked}
          previous={preset && !choosing && !preview ? editor.editDestination : undefined}
          onBack={preview ? back : close}
          onSave={save}
          enabled={preset ? form.enabled : undefined}
          onEnable={editor.toggleEnabled}
        />
      </form>
    </Dialog>
  )
}
