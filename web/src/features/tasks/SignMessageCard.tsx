import { ArrowDown, ArrowUp, Clock3, Timer, Trash2 } from 'lucide-react'
import { Button, Field, Icon } from '../../components/ui'
import type { StepInput } from '../../lib/taskForm'
import { DelayFields } from './SignBatchPanel'
import type { EditorFields } from './TaskFields'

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

export interface MessageSlot {
  step: StepInput
  index: number
  wait?: StepInput
}

export function MessageCard({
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
    <div className={`sign-message ${position > 0 ? 'has-trigger' : ''}`}>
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
      {position > 0 ? (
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
      ) : (
        wait && (
          <DelayFields
            id={`task-step-${index - 1}`}
            label="首条前延迟"
            delay={wait}
            onChange={onDelay}
            disabled={full && !wait}
            error={errors[`step-${index - 1}`]}
          />
        )
      )}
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
