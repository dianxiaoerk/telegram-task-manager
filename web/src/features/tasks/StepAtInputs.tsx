import type { TaskForm } from '../../lib/taskForm'
import { Button, Field } from '../../components/ui'
import type { EditorFields } from './TaskFields'
import { withoutStepTiming } from './signWaves'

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

function hiddenTimingHint(form: TaskForm, index: number): string {
  const step = form.steps[index]
  if (form.kind !== 'sign') return '指定时间仅用于签到任务。'
  if (!form.scheduled) return '未开启「每天在指定时间运行」时指定时间不会生效。'
  if (index === 0 || step?.type === 'wait' || step?.type === 'click')
    return '该步骤不支持单独指定时间。'
  return '上一步为等待步骤，暂不能单独指定时间。'
}

export function StepAtInputs({
  form,
  update,
  errors,
  index,
}: Pick<EditorFields, 'form' | 'update' | 'errors'> & { index: number }) {
  const step = form.steps[index]
  if (!step) return null
  const editable = canEditStepAt(form, index)
  const hasJitter = step.jitter !== undefined && step.jitter.trim() !== ''
  if (!editable && step.at === undefined && !hasJitter) return null
  const patch = (changes: Partial<typeof step>) =>
    update(
      'steps',
      form.steps.map((item, at) => (at === index ? { ...item, ...changes } : item)),
    )
  const clearTiming = () =>
    update(
      'steps',
      form.steps.map((item, at) => (at === index ? withoutStepTiming(item) : item)),
    )
  return (
    <div className="step-at-inputs">
      {!editable && (
        <div className="step-at-cleanup">
          <p className="field-hint">{hiddenTimingHint(form, index)}可修改下方字段或一键清除。</p>
          <Button variant="ghost" onClick={clearTiming}>
            清除指定时间
          </Button>
        </div>
      )}
      {(editable || step.at !== undefined) && (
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
      )}
      {(editable ? step.at !== undefined : hasJitter) && (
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
