import type { TaskForm } from '../../lib/taskForm'
import { Field } from '../../components/ui'
import type { EditorFields } from './TaskFields'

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

export function StepAtInputs({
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
