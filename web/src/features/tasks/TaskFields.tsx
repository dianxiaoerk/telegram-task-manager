import { useState } from 'react'
import { ArrowDown, ArrowUp, Plus, Trash2 } from 'lucide-react'
import { newIdentifier } from '../../lib/identifiers'
import { commonTimezones, kindLabel } from '../../lib/format'
import {
  changeClickDelayMode,
  clickDelayMode,
  clickDelayPreview,
  type ClickDelayInput,
} from '../../lib/clickDelay'
import type { TaskKind } from '../../types'
import type { TaskForm } from '../../lib/taskForm'
import { Button, Field } from '../../components/ui'
import type { useTaskEditor } from './useTaskEditor'

export type EditorFields = Pick<
  ReturnType<typeof useTaskEditor>,
  'form' | 'update' | 'change' | 'errors'
> & { onBatchChange?: (open: boolean) => void }

export function KindPicker({ form, update }: EditorFields) {
  return (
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
  )
}
export function ScheduleFields({ form, update, errors }: EditorFields) {
  const [editingCustom, setEditingCustom] = useState(false)
  const custom = editingCustom || !commonTimezones.has(form.timezone)
  return (
    <>
      <label className="check-row">
        <input
          type="checkbox"
          checked={form.scheduled}
          onChange={(event) => update('scheduled', event.target.checked)}
        />
        <span>
          <strong>每天在指定时间运行</strong>
          <small>关闭后仅手动执行，需在详情中确认发送。</small>
        </span>
      </label>
      {form.scheduled && (
        <>
          <div className="form-grid">
            <Field label="执行时间" htmlFor="task-time" error={errors.time}>
              <input
                type="time"
                value={form.time}
                onChange={(event) => update('time', event.target.value)}
              />
            </Field>
            <Field label="时区" htmlFor="task-timezone-choice">
              <select
                value={custom ? '' : form.timezone}
                onChange={(event) => {
                  const value = event.target.value
                  setEditingCustom(!value)
                  update('timezone', value)
                }}
              >
                {Array.from(commonTimezones, ([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
                <option value="">其他时区</option>
              </select>
            </Field>
          </div>
          {custom && (
            <Field
              label="时区标识"
              htmlFor="task-timezone"
              error={errors.timezone}
              hint="填写 IANA 时区标识，例如 America/Los_Angeles。"
            >
              <input
                value={form.timezone}
                spellCheck={false}
                onChange={(event) => update('timezone', event.target.value)}
              />
            </Field>
          )}
        </>
      )}
    </>
  )
}

export function ReplyFields({ form, update, errors }: EditorFields) {
  return (
    <>
      <Field label="回复内容 *" htmlFor="task-reply_text" error={errors.reply_text}>
        <textarea
          rows={4}
          value={form.reply_text}
          placeholder="输入发送给对方的回复"
          maxLength={4096}
          onChange={(event) => update('reply_text', event.target.value)}
        />
      </Field>
      <div className="form-grid">
        <Field label="每日回复上限" htmlFor="task-daily_limit" error={errors.daily_limit}>
          <input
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
    </>
  )
}

export function ButtonMode({ form, update }: Pick<EditorFields, 'form' | 'update'>) {
  return (
    <Field
      label="按钮匹配方式"
      htmlFor="task-button_mode"
      hint="包含匹配会忽略空格，可适配表情和人数后缀。多个按钮同时匹配时停止。"
    >
      <select
        value={form.button_mode ?? 'exact'}
        onChange={(event) =>
          update('button_mode', event.target.value === 'contains' ? 'contains' : 'exact')
        }
      >
        <option value="contains">包含文字</option>
        <option value="exact">完全相同</option>
      </select>
    </Field>
  )
}

export function DelayFields({
  form,
  update,
  errors,
  index,
}: Pick<EditorFields, 'form' | 'update' | 'errors'> & { index: number }) {
  const step = form.steps[index]
  const mode = clickDelayMode(step)
  const random = mode === 'random'
  function change(values: ClickDelayInput) {
    update(
      'steps',
      form.steps.map((item, at) => (at === index ? { ...item, ...values } : item)),
    )
  }
  return (
    <fieldset className="activity-delay" aria-describedby={`task-step-${index}-delay-preview`}>
      <legend>点击前等待</legend>
      <div className="activity-delay-modes">
        {(
          [
            ['immediate', '立即执行'],
            ['fixed', '固定延迟'],
            ['random', '随机区间'],
          ] as const
        ).map(([value, label]) => (
          <label key={value}>
            <input
              type="radio"
              name={`click-delay-${step.id}`}
              checked={mode === value}
              onChange={() => change(changeClickDelayMode(step, value))}
            />
            {label}
          </label>
        ))}
      </div>
      {mode !== 'immediate' && (
        <div className={`activity-delay-inputs${random ? ' is-range' : ''}`}>
          <Field
            label={random ? '最短等待（秒）' : '固定等待（秒）'}
            htmlFor={`task-step-${index}-delay`}
            error={errors[`step-${index}-delay`]}
          >
            <input
              type="number"
              min={0}
              max={300}
              step="any"
              inputMode="decimal"
              value={step.delay ?? (random ? '0' : '')}
              onChange={(event) => change({ delayMode: mode, delay: event.target.value })}
            />
          </Field>
          {random && (
            <>
              <span className="activity-delay-range" aria-hidden="true">
                ～
              </span>
              <Field
                label="最长等待（秒）"
                htmlFor={`task-step-${index}-max`}
                error={errors[`step-${index}-max`]}
              >
                <input
                  type="number"
                  min={0}
                  max={300}
                  step="any"
                  inputMode="decimal"
                  value={step.delayMax ?? ''}
                  onChange={(event) => change({ delayMode: mode, delayMax: event.target.value })}
                />
              </Field>
            </>
          )}
        </div>
      )}
      <p id={`task-step-${index}-delay-preview`} className="field-hint" role="status">
        {clickDelayPreview(step)}
      </p>
    </fieldset>
  )
}

export function MatchFields({ form, update, errors }: EditorFields) {
  return (
    <>
      <p className="section-help">包含词命中任一项即可，出现排除词就跳过。留空的条件不参与筛选。</p>
      {form.kind === 'monitor' && <ButtonMode form={form} update={update} />}
      <div className="form-grid">
        <Field label="正文包含" htmlFor="task-include" error={errors.include} hint="每行一个关键词">
          <textarea
            id="task-include"
            rows={3}
            value={form.include}
            placeholder="例如：签到成功"
            onChange={(event) => update('include', event.target.value)}
          />
        </Field>
        <Field label="正文排除" htmlFor="task-exclude" error={errors.exclude} hint="每行一个关键词">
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
    </>
  )
}

export function canEditStepAt(form: TaskForm, index: number) {
  const step = form.steps[index]
  return (
    form.kind === 'sign' &&
    form.scheduled &&
    (step?.type === 'send' || step?.type === 'random-send') &&
    index > 0 &&
    form.steps[index - 1]?.type !== 'wait'
  )
}

function StepAtInputs({
  form,
  update,
  errors,
  index,
}: Pick<EditorFields, 'form' | 'update' | 'errors'> & { index: number }) {
  const step = form.steps[index]
  if (!canEditStepAt(form, index)) return null
  const patch = (changes: Partial<typeof step>) =>
    update(
      'steps',
      form.steps.map((item, at) => (at === index ? { ...item, ...changes } : item)),
    )
  return (
    <div className="step-at-inputs">
      <Field
        label="指定发送时间（可选）"
        htmlFor={`task-step-${index}-at`}
        error={errors[`step-${index}-at`]}
        hint={step.at === undefined ? '留空则按前序间隔等待' : '设置后本步骤开启独立时段'}
      >
        <input
          type="time"
          value={step.at ?? ''}
          onChange={(event) => {
            const value = event.target.value
            patch(value ? { at: value } : { at: undefined, jitter: undefined })
          }}
        />
      </Field>
      {step.at !== undefined && (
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
            onChange={(event) => patch({ jitter: event.target.value })}
          />
        </Field>
      )}
    </div>
  )
}

export function StepFields({ form, update, errors }: EditorFields) {
  const move = (index: number, direction: number) => {
    const steps = [...form.steps]
    ;[steps[index], steps[index + direction]] = [steps[index + direction], steps[index]]
    update('steps', steps)
  }

  return (
    <>
      <p className="section-help">
        依次添加消息、等待或点击，最多 20 步。
        {form.kind === 'sign'
          ? '每个发送步骤各发一条消息，可在两条之间添加等待。随机发言会从备选消息中抽取一条。点击仅适用于私聊机器人明确回复本次指令的按钮。'
          : '点击前将复核触发消息及唯一按钮。'}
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
                            maxValue: undefined,
                            packet: undefined,
                            activity: undefined,
                            delayMode: undefined,
                            delay: undefined,
                            delayMax: undefined,
                            at: undefined,
                            jitter: undefined,
                          }
                        : item,
                    ),
                  )
                }
              >
                <option value="send">发送消息</option>
                {(form.kind === 'sign' || step.type === 'random-send') && (
                  <option value="random-send">随机发言</option>
                )}
                <option value="wait">等待</option>
                <option value="click">点击按钮</option>
              </select>
              <Field
                label={
                  step.type === 'wait'
                    ? '等待秒数'
                    : step.type === 'send'
                      ? '消息内容'
                      : step.type === 'random-send'
                        ? '备选消息'
                        : '按钮文字'
                }
                htmlFor={`task-step-${index}`}
                hint={
                  step.type === 'random-send'
                    ? '每行一条备选消息，每次执行这个步骤独立抽取。'
                    : undefined
                }
                error={errors[`step-${index}`]}
              >
                {step.type === 'send' || step.type === 'random-send' ? (
                  <textarea
                    rows={step.type === 'random-send' ? 4 : 2}
                    value={step.value}
                    placeholder="例如：签到 或 /checkin"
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
                    type={step.type === 'wait' ? 'number' : 'text'}
                    min={step.type === 'wait' ? 0 : undefined}
                    step={step.type === 'wait' ? 'any' : undefined}
                    value={step.value}
                    placeholder={step.type === 'wait' ? '例如：2' : '需要精确匹配的完整文字'}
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
              <StepAtInputs form={form} update={update} errors={errors} index={index} />
              {step.type === 'wait' && (
                <Field label="随机上限（秒）" htmlFor={`task-max-${index}`}>
                  <input
                    type="number"
                    min={0}
                    max={3600}
                    step="any"
                    placeholder="留空固定"
                    value={step.maxValue ?? ''}
                    onChange={(event) =>
                      update(
                        'steps',
                        form.steps.map((item, at) =>
                          at === index ? { ...item, maxValue: event.target.value } : item,
                        ),
                      )
                    }
                  />
                </Field>
              )}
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
            {form.kind === 'monitor' && step.type === 'click' && (
              <DelayFields form={form} update={update} errors={errors} index={index} />
            )}
          </div>
        ))}
      </div>
      <Button
        icon={Plus}
        disabled={form.steps.length >= 20}
        onClick={() =>
          update('steps', [...form.steps, { id: newIdentifier(), type: 'send', value: '' }])
        }
      >
        添加步骤
      </Button>
    </>
  )
}
