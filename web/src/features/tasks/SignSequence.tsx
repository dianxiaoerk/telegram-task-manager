import { useLayoutEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, Clock3, ListPlus, Plus, Timer, Trash2 } from 'lucide-react'
import { Button, Field, Icon } from '../../components/ui'
import { newIdentifier } from '../../lib/identifiers'
import type { StepInput } from '../../lib/taskForm'
import { computeSignTimeline } from '../../lib/signTiming'
import { BatchPanel, DelayFields, limitError } from './SignBatchPanel'
import {
  supportsSignSequence,
  moveMessageSlot,
  removeMessageSlot,
  switchMessageMode,
  waveWorstWaits,
} from './signWaves'
import type { EditorFields } from './TaskFields'
import './sign-sequence.css'

export { supportsSignSequence }
const stepLimit = 20
const defaultInterval = '5'

function AtTimeFields({
  index,
  ordinal,
  step,
  errors,
  onPatch,
}: {
  index: number
  ordinal: number
  step: StepInput
  errors: Record<string, string>
  onPatch: (patch: Partial<StepInput>) => void
}) {
  const atError = errors[`step-${index}-at`]
  return (
    <div
      className={`sign-delay sign-at-fields ${atError || errors[`step-${index}-jitter`] ? 'field-invalid' : ''}`}
    >
      <Field
        label={`第 ${ordinal} 条发送时间`}
        htmlFor={`task-step-${index}-at`}
        error={atError}
        hint={!step.at?.trim() ? '请选择一个晚于上一时段的发送时间（HH:MM）。' : undefined}
      >
        <input
          type="time"
          value={step.at ?? ''}
          onChange={(event) => onPatch({ at: event.target.value })}
        />
      </Field>
      <Field
        label="随机延迟上限（秒）"
        htmlFor={`task-step-${index}-jitter`}
        error={errors[`step-${index}-jitter`]}
      >
        <input
          type="number"
          min={0}
          max={3600}
          step="any"
          placeholder="留空准点"
          value={step.jitter ?? ''}
          onChange={(event) => onPatch({ jitter: event.target.value })}
        />
      </Field>
    </div>
  )
}

function MessageTiming({
  position,
  index,
  form,
  step,
  wait,
  full,
  errors,
  onSwitch,
  onDelay,
  onPatch,
}: {
  position: number
  index: number
  form: EditorFields['form']
  step: StepInput
  wait?: StepInput
  full: boolean
  errors: Record<string, string>
  onSwitch: (mode: 'interval' | 'at') => void
  onDelay: (delay: { value: string; maxValue?: string }) => void
  onPatch: (patch: Partial<StepInput>) => void
}) {
  if (position === 0) {
    return wait ? (
      <DelayFields
        id={`task-step-${index - 1}`}
        label="首条前延迟"
        delay={wait}
        onChange={onDelay}
        disabled={full && !wait}
        error={errors[`step-${index - 1}`]}
      />
    ) : null
  }
  const isAt = step.at !== undefined
  return (
    <div className="sign-timing-box">
      <fieldset className="sign-trigger-fieldset">
        <legend className="sr-only">第 {position + 1} 条消息触发方式</legend>
        <div className="activity-delay-modes sign-trigger-modes">
          <label>
            <input
              type="radio"
              name={`sign-trigger-mode-${step.id}`}
              value="interval"
              checked={!isAt}
              onChange={() => onSwitch('interval')}
            />
            <Icon icon={Timer} size={14} />
            按间隔等待
          </label>
          <label title={!form.scheduled && !isAt ? '开启每日计划后可用' : undefined}>
            <input
              type="radio"
              name={`sign-trigger-mode-${step.id}`}
              value="at"
              checked={isAt}
              disabled={!form.scheduled && !isAt}
              onChange={() => onSwitch('at')}
            />
            <Icon icon={Clock3} size={14} />
            指定发送时间
          </label>
        </div>
        {!form.scheduled && !isAt && (
          <p className="field-hint sign-mode-hint">指定发送时间：开启每日计划后可用</p>
        )}
      </fieldset>
      {isAt ? (
        <AtTimeFields
          index={index}
          ordinal={position + 1}
          step={step}
          errors={errors}
          onPatch={onPatch}
        />
      ) : (
        <DelayFields
          id={wait ? `task-step-${index - 1}` : `sign-gap-${step.id}`}
          label={`第 ${position + 1} 条前间隔`}
          delay={wait ?? { value: '0' }}
          onChange={onDelay}
          disabled={full && !wait}
          error={wait ? errors[`step-${index - 1}`] : undefined}
        />
      )}
    </div>
  )
}

interface MessageSlot {
  step: StepInput
  index: number
  wait?: StepInput
}

function MessageCard({
  slot,
  position,
  count,
  form,
  errors,
  full,
  onSwitch,
  onDelay,
  onPatch,
  onEdit,
  onMove,
  onRemove,
}: {
  slot: MessageSlot
  position: number
  count: number
  form: EditorFields['form']
  errors: Record<string, string>
  full: boolean
  onSwitch: (mode: 'interval' | 'at') => void
  onDelay: (delay: { value: string; maxValue?: string }) => void
  onPatch: (patch: Partial<StepInput>) => void
  onEdit: (value: string) => void
  onMove: (direction: number) => void
  onRemove: () => void
}) {
  const { step, index, wait } = slot
  const single = count === 1
  const label = single ? '签到指令' : `第 ${position + 1} 条消息`
  return (
    <div className="sign-message">
      <MessageTiming
        position={position}
        index={index}
        form={form}
        step={step}
        wait={wait}
        full={full}
        errors={errors}
        onSwitch={onSwitch}
        onDelay={onDelay}
        onPatch={onPatch}
      />
      <div className="sign-content">
        <Field
          label={label + ' *'}
          htmlFor={`task-step-${index}`}
          hint={single ? '按群公告填写签到指令。同一输入框内换行仍是一条消息。' : undefined}
          error={errors[`step-${index}`]}
        >
          <textarea
            rows={2}
            value={step.value}
            placeholder="例如：签到 或 /checkin"
            onChange={(event) => onEdit(event.target.value)}
          />
        </Field>
        {!single && (
          <div className="sign-message-actions">
            <Button
              variant="ghost"
              className="icon-button"
              icon={ArrowUp}
              aria-label={'上移' + label}
              disabled={position === 0}
              onClick={() => onMove(-1)}
            />
            <Button
              variant="ghost"
              className="icon-button"
              icon={ArrowDown}
              aria-label={'下移' + label}
              disabled={position === count - 1}
              onClick={() => onMove(1)}
            />
            <Button
              variant="ghost"
              className="icon-button danger-text"
              icon={Trash2}
              aria-label={'删除' + label}
              onClick={onRemove}
            />
          </div>
        )}
      </div>
      {single && (
        <div className="example-choices">
          <span>常用写法</span>
          {['签到', '/checkin', '/sign'].map((value) => (
            <Button key={value} onClick={() => onEdit(value)}>
              {value}
            </Button>
          ))}
        </div>
      )}
    </div>
  )
}

export function SignSequence({ form, errors, update, onBatchChange }: EditorFields) {
  const { steps } = form
  const [batch, setBatch] = useState<'import' | 'interval'>()
  useLayoutEffect(() => {
    onBatchChange?.(!!batch)
    return () => onBatchChange?.(false)
  }, [batch, onBatchChange])
  const focusTarget = useRef<string | null>(null)
  useLayoutEffect(() => {
    if (focusTarget.current) document.getElementById(focusTarget.current)?.focus()
    focusTarget.current = null
  }, [steps, batch])

  const messages = steps.flatMap((step, index) => {
    const wait = steps[index - 1]?.type === 'wait' ? steps[index - 1] : undefined
    return step.type === 'send' ? [{ step, index, wait }] : []
  })
  const single = messages.length === 1
  const leading = messages[0]?.wait
  const full = steps.length >= stepLimit
  const worstWaits = waveWorstWaits(steps)
  const maxWaveWait = Math.max(0, ...worstWaits)
  const wavesCount = worstWaits.length
  const error = errors.steps || limitError(steps.length, maxWaveWait, wavesCount > 1)

  function changeBatch(mode?: 'import' | 'interval') {
    focusTarget.current = mode
      ? mode === 'import'
        ? 'sign-import'
        : 'sign-batch-delay'
      : `sign-${batch}-button`
    setBatch(mode)
  }

  function editMessage(index: number, value: string) {
    update(
      'steps',
      steps.map((step, at) => (at === index ? { ...step, value } : step)),
    )
  }

  function patchStep(index: number, patch: Partial<StepInput>) {
    update(
      'steps',
      steps.map((step, at) => (at === index ? { ...step, ...patch } : step)),
    )
  }

  function editDelay(position: number, delay: { value: string; maxValue?: string }) {
    const { index, wait } = messages[position]
    const next = [...steps]
    const skip = position > 0 && delay.value === '0' && !delay.maxValue
    const replacement = skip
      ? []
      : [wait ? { ...wait, ...delay } : { id: newIdentifier(), type: 'wait' as const, ...delay }]
    next.splice(wait ? index - 1 : index, wait ? 1 : 0, ...replacement)
    update('steps', next)
  }

  function remove(position: number) {
    const { index, wait } = messages[position]
    const start = position > 0 && wait ? index - 1 : index
    if (messages.length === 2 && batch === 'interval') setBatch(undefined)
    const next = removeMessageSlot(steps, messages, position)
    const from = Math.min(start, next.length - 1)
    const following = next.findIndex((step, at) => at >= Math.max(0, from) && step.type === 'send')
    focusTarget.current = `task-step-${following < 0 ? next.length - 1 : following}`
    update('steps', next)
  }

  function append() {
    const next = [...steps]
    if (addWithWait) next.push({ id: newIdentifier(), type: 'wait', value: defaultInterval })
    next.push({ id: newIdentifier(), type: 'send', value: '' })
    focusTarget.current = `task-step-${next.length - 1}`
    update('steps', next)
  }

  const addWithWait =
    steps.length + 2 <= stepLimit &&
    worstWaits[worstWaits.length - 1] + Number(defaultInterval) <= 7200
  const overlapWarnings = computeSignTimeline(form).warnings

  const handlers = {
    onSwitch: (position: number, mode: 'interval' | 'at') =>
      update('steps', switchMessageMode(steps, position, mode, form.time || '09:00')),
    onDelay: editDelay,
    onPatch: patchStep,
    onEdit: editMessage,
    onMove: (position: number, direction: number) =>
      update('steps', moveMessageSlot(steps, messages, position, direction)),
    onRemove: remove,
  }

  return (
    <div className="sign-sequence">
      <div className="sign-overview">
        <label>
          <input
            type="checkbox"
            checked={!!leading}
            disabled={!leading && full}
            onChange={() =>
              update(
                'steps',
                leading
                  ? steps.slice(1)
                  : [{ id: newIdentifier(), type: 'wait', value: '0' }, ...steps],
              )
            }
          />
          首条前延迟
        </label>
        <span aria-live="polite">
          {messages.length} 条消息 · {wavesCount > 1 ? `${wavesCount} 个时段 · ` : ''}
          {steps.length} / {stepLimit} 步
          {maxWaveWait > 0 && ` · 最长等待 ${Number(maxWaveWait.toPrecision(12))} 秒`}
        </span>
      </div>
      {!single && (
        <p className="field-hint">
          按顺序发送，同一输入框内换行仍是一条消息。间隔填 0
          可连续发送，填写上限后在两者之间随机等待；也可为第 2 条起的消息指定发送时间。
        </p>
      )}
      {error && (
        <p id="task-steps" role="alert" tabIndex={-1} className="field-error">
          {error}
        </p>
      )}
      {messages.map((slot, position) => (
        <MessageCard
          key={slot.step.id}
          slot={slot}
          position={position}
          count={messages.length}
          form={form}
          errors={errors}
          full={full}
          onSwitch={(mode) => handlers.onSwitch(position, mode)}
          onDelay={(delay) => handlers.onDelay(position, delay)}
          onPatch={(patch) => handlers.onPatch(slot.index, patch)}
          onEdit={(value) => handlers.onEdit(slot.index, value)}
          onMove={(direction) => handlers.onMove(position, direction)}
          onRemove={() => handlers.onRemove(position)}
        />
      ))}
      {overlapWarnings.length > 0 && (
        <div className="sign-overlap-warnings" role="status">
          {overlapWarnings.map((text, i) => (
            <p key={i} className="sign-overlap-warning">
              {text}
            </p>
          ))}
        </div>
      )}
      {batch ? (
        <BatchPanel
          steps={steps}
          mode={batch}
          apply={(next) => update('steps', next)}
          close={() => changeBatch()}
        />
      ) : (
        <div className="sign-actions">
          <Button icon={Plus} onClick={append} disabled={full}>
            添加消息
          </Button>
          <Button id="sign-import-button" icon={ListPlus} onClick={() => changeBatch('import')}>
            按行导入
          </Button>
          {!single && (
            <Button id="sign-interval-button" icon={Timer} onClick={() => changeBatch('interval')}>
              批量设置间隔
            </Button>
          )}
        </div>
      )}
      {full && <p className="field-hint">已达 20 步。删除消息或将间隔设为 0 可腾出步骤。</p>}
      {!full && !addWithWait && (
        <p className="field-hint">当前时段剩余步数或等待时间不足，新增消息将无间隔发送。</p>
      )}
    </div>
  )
}
