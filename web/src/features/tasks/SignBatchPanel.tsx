import { useState, type KeyboardEvent } from 'react'
import { Check, Timer } from 'lucide-react'
import { Button, Field, Icon } from '../../components/ui'
import { lines } from '../../lib/format'
import { newIdentifier } from '../../lib/identifiers'
import type { StepInput } from '../../lib/taskForm'
import { DEFAULT_INTERVAL, STEP_LIMIT, WAVE_WAIT_LIMIT, newWait, worstWaveWait } from './signWaves'

type Delay = Pick<StepInput, 'value' | 'maxValue'>
export type BatchMode = 'import' | 'interval'

export function longestWait({ value, maxValue }: Delay) {
  return Number(maxValue?.trim() || value)
}

export function delayError({ value, maxValue }: Delay) {
  const min = Number(value)
  if (!value.trim() || !Number.isFinite(min) || min < 0 || min > 3600)
    return '等待时间请填写 0 至 3600 秒，可填小数。'
  if (maxValue?.trim()) {
    const max = Number(maxValue)
    if (!Number.isFinite(max) || max < min || max > 3600)
      return '随机上限不能小于等待时间，且最多为 3600 秒。'
  }
}

export function DelayFields({
  id,
  label,
  delay,
  onChange,
  disabled,
  error = delayError(delay),
}: {
  id: string
  label: string
  delay: Delay
  onChange: (delay: Delay) => void
  disabled?: boolean
  error?: string
}) {
  const input = {
    type: 'number',
    inputMode: 'decimal' as const,
    step: 'any',
    min: 0,
    max: 3600,
    disabled,
    onKeyDown: (event: KeyboardEvent<HTMLInputElement>) => {
      if (event.key === 'Enter') event.preventDefault()
    },
    'aria-invalid': error ? true : undefined,
    'aria-describedby': error ? id + '-error' : undefined,
  }
  return (
    <div className={`sign-delay ${error ? 'field-invalid' : ''}`}>
      <label>
        <span>
          <Icon icon={Timer} size={16} />
          {label}（秒）
        </span>
        <input
          {...input}
          id={id}
          value={delay.value}
          onChange={(event) => onChange({ ...delay, value: event.target.value })}
        />
      </label>
      <label>
        随机上限（秒）
        <input
          {...input}
          id={id + '-max'}
          aria-label={label + '随机上限（秒）'}
          placeholder="留空固定"
          value={delay.maxValue ?? ''}
          onChange={(event) => onChange({ ...delay, maxValue: event.target.value })}
        />
      </label>
      {error && (
        <p className="field-error" role="alert" id={id + '-error'}>
          {error}
        </p>
      )}
    </div>
  )
}

export function limitError(count: number, total: number, multiWave = false) {
  if (count > STEP_LIMIT) return `共需 ${count} 步，最多 20 步。可减少消息或将间隔设为 0。`
  if (total > WAVE_WAIT_LIMIT)
    return multiWave
      ? '单个时段内累计等待最多 7200 秒，随机等待按上限计算。'
      : '累计等待最多 7200 秒，随机等待按上限计算。'
}

function applyIntervalBatch(steps: StepInput[], delay: Delay): StepInput[] {
  const needsWait = Number(delay.value) !== 0 || !!delay.maxValue?.trim()
  const messages = steps.filter((step) => step.type === 'send')
  const next: StepInput[] = []
  if (steps[0]?.type === 'wait' && steps[1]?.type === 'send') next.push(steps[0])
  messages.forEach((msg, position) => {
    if (position > 0 && msg.at === undefined && needsWait) next.push(newWait(delay))
    next.push(msg)
  })
  return next
}

function importPreview(
  steps: StepInput[],
  values: string[],
  delay: Delay,
  append: boolean,
): StepInput[] {
  const lead = steps[0]?.type === 'wait' && steps[1]?.at === undefined ? steps[0] : undefined
  const base = append ? steps : lead ? [lead] : []
  const next = [...base]
  const needsWait = Number(delay.value) !== 0 || !!delay.maxValue
  values.forEach((value, i) => {
    if (needsWait && (append || i > 0)) next.push(newWait(delay))
    next.push({ id: newIdentifier(), type: 'send', value })
  })
  return next
}

export function BatchPanel({
  steps,
  mode,
  apply,
  close,
}: {
  steps: StepInput[]
  mode: BatchMode
  apply: (next: StepInput[]) => void
  close: () => void
}) {
  const importing = mode === 'import'
  const messages = steps.filter((step) => step.type === 'send')
  const intervalMessages = messages.filter((m) => m.at === undefined)
  const hasScheduled = messages.some((m) => m.at !== undefined)
  const [text, setText] = useState('')
  const [replace, setReplace] = useState(messages.length === 1 && !messages[0].value.trim())
  const [delay, setDelay] = useState<Delay>({ value: DEFAULT_INTERVAL })
  const values = lines(text)
  const append = importing && !replace
  const count = importing ? values.length : intervalMessages.length
  const gaps = importing
    ? Math.max(0, count - (append ? 0 : 1))
    : intervalMessages.filter((m) => messages.indexOf(m) > 0).length
  const invalidDelay = gaps > 0 && !!delayError(delay)
  const tooLong = values.findIndex((line) => [...line].length > 4096)
  const preview = importing
    ? importPreview(steps, values, delay, append)
    : applyIntervalBatch(steps, delay)
  const total = importing
    ? preview.reduce((sum, s) => sum + (s.type === 'wait' ? longestWait(s) : 0), 0)
    : worstWaveWait(preview)
  const error =
    tooLong >= 0
      ? `第 ${tooLong + 1} 条导入消息超过 4096 个字符，请缩短后再导入。`
      : !invalidDelay
        ? limitError(preview.length, total, hasScheduled)
        : undefined
  const importAction = append ? '追加' : '替换'
  const action = importing
    ? count
      ? `${append ? '追加' : '替换为'} ${count} 条消息`
      : importAction + '消息'
    : `应用到 ${gaps} 个间隔`

  function submit() {
    apply(
      importing ? importPreview(steps, values, delay, append) : applyIntervalBatch(steps, delay),
    )
    close()
  }

  return (
    <div className="sign-batch">
      {importing ? (
        <>
          <Field
            label="每行一条消息"
            htmlFor="sign-import"
            hint="忽略空行，保留重复消息。首条前延迟不变。"
          >
            <textarea
              rows={4}
              value={text}
              placeholder={'签到\n/checkin\n/sign'}
              onChange={(event) => setText(event.target.value)}
            />
          </Field>
          <label className="sign-replace">
            <input
              type="checkbox"
              checked={replace}
              onChange={(event) => setReplace(event.target.checked)}
            />
            替换现有消息
          </label>
        </>
      ) : (
        <>
          <p>统一设置消息之间的间隔，首条前延迟不变。</p>
          {hasScheduled && (
            <p className="field-hint">
              已设为「指定发送时间」的消息不受影响，将完整保留其指定时刻。
            </p>
          )}
        </>
      )}
      {(!importing || append || count !== 1) && (
        <DelayFields
          id="sign-batch-delay"
          label={importing ? '新增间隔' : '统一间隔'}
          delay={delay}
          onChange={setDelay}
        />
      )}
      {error && (
        <p className="field-error" role="alert">
          {error}
        </p>
      )}
      <div className="sign-actions">
        <Button
          icon={Check}
          variant="primary"
          disabled={
            !count ||
            (importing ? gaps === 0 && count === 1 && append : gaps === 0) ||
            invalidDelay ||
            !!error
          }
          onClick={submit}
        >
          {action}
        </Button>
        <Button variant="ghost" onClick={close}>
          {importing ? '取消导入' : '取消批量设置'}
        </Button>
      </div>
    </div>
  )
}
